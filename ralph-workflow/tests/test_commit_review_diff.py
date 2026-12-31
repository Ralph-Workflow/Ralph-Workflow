from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from git import Repo

from ralph.git.proposal_seal import seal_pending
from ralph.policy.models import (
    ArtifactsPolicy,
    LoopCounterConfig,
    PhaseDefinition,
    PhaseLoopPolicy,
    PhaseTransition,
    PipelinePolicy,
)
from ralph.prompts._commit_diff import (
    _UNTRACKED_HEADER,
    commit_generation_diff,
    commit_review_diff,
)
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.memory import MemoryWorkspace

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.timeout_seconds(5)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_commit_review_diff_and_prompt_redact_recognized_secrets": (
        "the reviewer has to see that a file with a secret name is in the change, or the leak "
        "stays unnoticed; the names are now expected and the contents stay forbidden"
    ),
}


def test_commit_review_diff_includes_untracked_binary(tmp_git_repo: Path) -> None:
    (tmp_git_repo / "accidental_binary.exe").write_bytes(b"\x00MZ")
    diff = commit_review_diff(tmp_git_repo)
    assert "accidental_binary.exe" in diff
    assert _UNTRACKED_HEADER in diff


def test_commit_review_diff_includes_untracked_temp_name_text(
    tmp_git_repo: Path,
) -> None:
    (tmp_git_repo / "scratch-note.txt").write_text("notes")
    diff = commit_review_diff(tmp_git_repo)
    assert "scratch-note.txt" in diff
    assert _UNTRACKED_HEADER in diff


def test_commit_review_diff_includes_untracked_log_file(tmp_git_repo: Path) -> None:
    (tmp_git_repo / "debug.log").write_text("debug output")
    diff = commit_review_diff(tmp_git_repo)
    assert "debug.log" in diff
    assert _UNTRACKED_HEADER in diff


def test_commit_review_diff_fallback_on_non_repo_path(tmp_path: Path) -> None:
    diff = commit_review_diff(tmp_path)
    assert diff == "(no diff available)"


def test_commit_review_prompt_includes_untracked_files_in_header(
    tmp_git_repo: Path,
) -> None:
    (tmp_git_repo / "accidental_binary.exe").write_bytes(b"\x00MZ")
    p = PipelinePolicy(
        phases={
            "development_commit_review": PhaseDefinition(
                drain="commit",
                role="commit_review",
                prompt_template="commit_review.jinja",
                transitions=PhaseTransition(
                    on_success="complete",
                    on_loopback="development_commit_review",
                    on_failure="failed_terminal",
                ),
                loop_policy=PhaseLoopPolicy(iteration_state_field="commit_review_iteration"),
            ),
            "complete": PhaseDefinition(
                drain="complete",
                role="terminal",
                terminal_outcome="success",
                transitions=PhaseTransition(on_success="complete"),
            ),
        },
        entry_phase="development_commit_review",
        terminal_phase="complete",
        loop_counters={"commit_review_iteration": LoopCounterConfig(default_max=3)},
    )
    ws = MemoryWorkspace(root=str(tmp_git_repo))
    ws.write("PROMPT.md", "x")
    ws.write(".agent/PLAN.md", "# Plan")
    caps = SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT)
    ctx = PromptPhaseContext(
        phase="development_commit_review",
        workspace=ws,
        pipeline_policy=p,
        session_caps=caps,
        workspace_root=tmp_git_repo,
    )
    rendered = ws.read(
        materialize_prompt_for_phase(
            ctx,
            PromptPhaseOptions(
                artifacts_policy=ArtifactsPolicy(artifacts={}),
                previous_phase=None,
            ),
        )
    )
    assert "accidental_binary.exe" in rendered
    assert _UNTRACKED_HEADER in rendered


@pytest.mark.timeout_seconds(10)
def test_commit_review_diff_and_prompt_redact_recognized_secrets(
    tmp_git_repo: Path,
) -> None:
    tracked_secret = tmp_git_repo / "private" / ".env"
    tracked_secret.parent.mkdir()
    tracked_secret.write_text("TOKEN=tracked-old-placeholder\n", encoding="utf-8")
    safe_file = tmp_git_repo / "safe.txt"
    safe_file.write_text("safe old value\n", encoding="utf-8")
    with Repo(tmp_git_repo) as repo:
        repo.index.add(["private/.env", "safe.txt"])
        repo.index.commit("seed cleanup disclosure regression")

    tracked_secret.write_text("TOKEN=tracked-new-placeholder\n", encoding="utf-8")
    safe_file.write_text("safe new value\n", encoding="utf-8")
    untracked_secret = tmp_git_repo / "local" / "credentials.json"
    untracked_secret.parent.mkdir()
    untracked_secret.write_text(
        '{"token":"untracked-placeholder"}\n',
        encoding="utf-8",
    )

    p = PipelinePolicy(
        phases={
            "development_commit_review": PhaseDefinition(
                drain="commit",
                role="commit_review",
                prompt_template="commit_review.jinja",
                transitions=PhaseTransition(
                    on_success="complete",
                    on_loopback="development_commit_review",
                    on_failure="failed_terminal",
                ),
                loop_policy=PhaseLoopPolicy(iteration_state_field="commit_review_iteration"),
            ),
            "complete": PhaseDefinition(
                drain="complete",
                role="terminal",
                terminal_outcome="success",
                transitions=PhaseTransition(on_success="complete"),
            ),
        },
        entry_phase="development_commit_review",
        terminal_phase="complete",
        loop_counters={"commit_review_iteration": LoopCounterConfig(default_max=3)},
    )
    ws = MemoryWorkspace(root=str(tmp_git_repo))
    ws.write("PROMPT.md", "x")
    ws.write(".agent/PLAN.md", "# Plan")
    ctx = PromptPhaseContext(
        phase="development_commit_review",
        workspace=ws,
        pipeline_policy=p,
        session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
        workspace_root=tmp_git_repo,
    )

    diff = commit_review_diff(tmp_git_repo)
    rendered = ws.read(
        materialize_prompt_for_phase(
            ctx,
            PromptPhaseOptions(
                artifacts_policy=ArtifactsPolicy(artifacts={}),
                previous_phase=None,
            ),
        )
    )

    for agent_input in (diff, rendered):
        assert "safe.txt" in agent_input
        assert "safe new value" in agent_input
        assert "## Files whose content is withheld" in agent_input
        assert "Normally such a file is not committed." in agent_input
        assert '- "private/.env" (changed)' in agent_input
        assert '- "local/credentials.json" (new)' in agent_input
        assert "tracked-old-placeholder" not in agent_input
        assert "tracked-new-placeholder" not in agent_input
        assert "untracked-placeholder" not in agent_input


_LONG_AGO = 1_000_000_000
_NOT_COMPARED = (
    "- content not shown, because Ralph could not compare it with the secret files of the "
    'commit: "app.py" (changed), "notes.txt" (new)'
)
_NOT_LISTED = "- no content shown, because Ralph could not list the changed files"


def _commit_all(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
        os.utime(root / name, (_LONG_AGO, _LONG_AGO))
    with Repo(root) as repo:
        repo.git.add("-A", "-f")
        repo.git.commit("-q", "-m", "seed")


@pytest.mark.timeout_seconds(10)
def test_a_sealed_proposal_names_its_secret_files_without_their_content(
    tmp_git_repo: Path,
) -> None:
    _commit_all(
        tmp_git_repo,
        {
            "config/.env": "made-up-1\n",
            "server.pem": "made-up-2\n",
            ".env.local": "made-up-3\n" * 20,
            "plan.txt": "made-up-4\n" * 20,
            "app.py": "old\n",
        },
    )
    (tmp_git_repo / "config" / ".env").write_text("made-up-5\n", encoding="utf-8")
    (tmp_git_repo / "server.pem").unlink()
    (tmp_git_repo / ".env.local").rename(tmp_git_repo / "notes.txt")
    (tmp_git_repo / "plan.txt").rename(tmp_git_repo / "id_rsa")
    (tmp_git_repo / "credentials.json").write_text("made-up-6\n", encoding="utf-8")
    (tmp_git_repo / "app.py").write_text("reviewed\n", encoding="utf-8")

    diff = commit_review_diff(tmp_git_repo, seal_pending(tmp_git_repo, "run", "1").ref)

    for line in (
        '- "config/.env" (changed)',
        '- "server.pem" (deleted)',
        '- ".env.local" (deleted)',
        '- "notes.txt" (new, with content like ".env.local")',
        '- "id_rsa" (new)',
        '- "plan.txt" (deleted, with content like "id_rsa")',
        '- "credentials.json" (new)',
    ):
        assert line in diff.splitlines()
    assert "+reviewed" in diff
    assert "made-up-" not in diff


@pytest.mark.parametrize("sealed", [True, False])
@pytest.mark.timeout_seconds(10)
def test_a_secret_under_another_name_stays_hidden_whatever_git_is_set_to(
    tmp_git_repo: Path, sealed: bool
) -> None:
    rows = "".join(f"made-up-{i}\n" for i in range(30))
    moved = "".join(f"other-{i}\n" for i in range(30))
    _commit_all(tmp_git_repo, {".env": rows, "a.txt": moved, "b.txt": moved + "end\n"})
    with Repo(tmp_git_repo) as repo:
        repo.git.config("diff.renameLimit", "1")
        repo.git.config("diff.renames", "false")
        for name in ("a.txt", "b.txt", ".env"):
            (tmp_git_repo / name).unlink()
        for name, text in {
            "c.txt": moved + "c\n",
            "d.txt": moved + "d\n",
            "one.txt": rows + "x\n",
            "two.txt": rows + "y\n",
        }.items():
            (tmp_git_repo / name).write_text(text, encoding="utf-8")
        repo.git.add("-A")

    ref = seal_pending(tmp_git_repo, "run", "1").ref if sealed else None
    diff = commit_review_diff(tmp_git_repo, ref)

    assert '- "one.txt" (new, with content like ".env")' in diff
    assert '- "two.txt" (new, with content like ".env")' in diff
    assert "+other-1" in diff
    assert "made-up-" not in diff


@pytest.mark.parametrize("sealed", [True, False])
@pytest.mark.timeout_seconds(10)
def test_an_exact_copy_of_a_secret_stays_hidden_under_any_name(
    tmp_git_repo: Path, sealed: bool
) -> None:
    _commit_all(
        tmp_git_repo,
        {
            "config/.env": "made-up-1\n",
            "empty.pem": "",
            "old-copy.txt": "made-up-1\n",
            "settings.txt": "old\n",
        },
    )
    for name, text in {
        "docs/größe *.txt": "made-up-1\n",
        "settings.txt": "made-up-1\n",
        "id_rsa": "made-up-2\n",
        "key-copy.txt": "made-up-2\n",
        "empty.py": "",
        "app.py": "written\n",
    }.items():
        (tmp_git_repo / name).parent.mkdir(exist_ok=True)
        (tmp_git_repo / name).write_text(text, encoding="utf-8")
    (tmp_git_repo / "old-copy.txt").unlink()
    with Repo(tmp_git_repo) as repo:
        repo.git.add("-A")

    ref = seal_pending(tmp_git_repo, "run", "1").ref if sealed else None
    diff = commit_review_diff(tmp_git_repo, ref)

    assert '- "docs/größe *.txt" (new, with content like "config/.env")' in diff
    assert '- "settings.txt" (changed, with content like "config/.env")' in diff
    assert '- "old-copy.txt" (deleted, with content like "config/.env")' in diff
    assert '- "key-copy.txt" (new, with content like "id_rsa")' in diff
    assert "b/empty.py" in diff
    assert "+written" in diff
    assert "made-up-" not in diff


@pytest.mark.parametrize(
    ("sealed", "missing_folder", "reason"),
    [
        (True, "HEAD:config", _NOT_COMPARED),
        (False, "HEAD:config", _NOT_COMPARED),
        (False, "HEAD^{tree}", _NOT_LISTED),
    ],
)
@pytest.mark.timeout_seconds(10)
def test_nothing_is_shown_when_the_files_of_the_commit_cannot_be_listed(
    tmp_git_repo: Path, sealed: bool, missing_folder: str, reason: str
) -> None:
    _commit_all(tmp_git_repo, {"config/.env": "made-up-1\n", "app.py": "made-up-2\n"})
    (tmp_git_repo / "notes.txt").write_text("made-up-1\n", encoding="utf-8")
    (tmp_git_repo / "app.py").write_text("made-up-3\n", encoding="utf-8")
    with Repo(tmp_git_repo) as repo:
        repo.git.add("-A")
        folder = str(repo.git.rev_parse(missing_folder))
    ref = seal_pending(tmp_git_repo, "run", "1").ref if sealed else None
    (tmp_git_repo / ".git" / "objects" / folder[:2] / folder[2:]).unlink()

    diff = commit_review_diff(tmp_git_repo, ref)

    assert reason in diff.splitlines()
    assert "made-up-" not in diff
    assert "made-up-" not in commit_generation_diff(tmp_git_repo)


def test_new_files_stay_hidden_when_they_cannot_be_compared_with_a_deleted_secret(
    tmp_git_repo: Path,
) -> None:
    _commit_all(tmp_git_repo, {".env": "made-up-1\n", "app.py": "old\n"})
    with Repo(tmp_git_repo) as repo:
        blob = str(repo.git.rev_parse("HEAD:.env"))
        (tmp_git_repo / ".env").rename(tmp_git_repo / "notes.txt")
        (tmp_git_repo / "app.py").write_text("written\n", encoding="utf-8")
        with (tmp_git_repo / "notes.txt").open("a", encoding="utf-8") as notes:
            notes.write("made-up-2\n")
        ref = seal_pending(tmp_git_repo, "run", "1").ref
    (tmp_git_repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()

    diff = commit_review_diff(tmp_git_repo, ref)

    assert '- "notes.txt" (new, with content like ".env")' in diff
    assert "+written" in diff
    assert "made-up-" not in diff


def test_a_long_list_of_withheld_files_is_cut(tmp_git_repo: Path) -> None:
    for i in range(102):
        (tmp_git_repo / f"{i}.pem").write_text("made-up", encoding="utf-8")
    lines = commit_review_diff(tmp_git_repo).splitlines()
    assert sum(line.endswith("(new)") for line in lines) == 100
    assert lines[-1] == "... and 2 more"


def test_a_commit_prompt_for_a_folder_inside_the_repository_withholds_secrets(
    tmp_git_repo: Path,
) -> None:
    _commit_all(tmp_git_repo, {"part/credentials.json": "made-up-1\n", "part/app.py": "old\n"})
    folder = tmp_git_repo / "part"
    (folder / "credentials.json").write_text("made-up-2\n", encoding="utf-8")
    (folder / "app.py").write_text("written\n", encoding="utf-8")
    ws = MemoryWorkspace(root=str(folder))
    ws.write("PROMPT.md", "x")
    ctx = PromptPhaseContext(
        phase="commit",
        workspace=ws,
        pipeline_policy=PipelinePolicy(
            phases={
                "commit": PhaseDefinition(
                    drain="commit",
                    role="commit",
                    prompt_template="commit_message.jinja",
                    transitions=PhaseTransition(on_success="complete"),
                ),
                "complete": PhaseDefinition(
                    drain="complete",
                    role="terminal",
                    terminal_outcome="success",
                    transitions=PhaseTransition(on_success="complete"),
                ),
            },
            entry_phase="commit",
            terminal_phase="complete",
        ),
        session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
        workspace_root=folder,
    )
    rendered = ws.read(
        materialize_prompt_for_phase(
            ctx,
            PromptPhaseOptions(
                artifacts_policy=ArtifactsPolicy(artifacts={}),
                previous_phase=None,
            ),
        )
    )
    assert "+written" in rendered
    assert "made-up-" not in rendered


def test_commit_review_diff_respects_gitignore(tmp_git_repo: Path) -> None:
    (tmp_git_repo / ".gitignore").write_text("*.generated\n")
    (tmp_git_repo / "noise.generated").write_text("ignored noise")
    (tmp_git_repo / "visible.tmp").write_text("visible noise")
    diff = commit_review_diff(tmp_git_repo)
    assert "noise.generated" not in diff
    assert "visible.tmp" in diff
    assert _UNTRACKED_HEADER in diff


def test_commit_review_diff_caps_untracked_list(tmp_git_repo: Path) -> None:
    for i in range(600):
        (tmp_git_repo / f"filler_{i}.tmp").write_text("x")
    diff = commit_review_diff(tmp_git_repo)
    assert _UNTRACKED_HEADER in diff
    visible_count = sum(1 for line in diff.splitlines() if line.startswith("filler_"))
    assert visible_count == 500
    assert "and 100 more untracked files not shown" in diff
    assert "filler_0.tmp" in diff
    for i in range(10):
        (tmp_git_repo / f"zzz_after_cap_{i}.tmp").write_text("x")
    diff = commit_review_diff(tmp_git_repo)
    assert _UNTRACKED_HEADER in diff
    visible_after = sum(1 for line in diff.splitlines() if line.startswith("filler_"))
    assert visible_after == 500
    assert "and 110 more untracked files not shown" in diff
    assert "zzz_after_cap_0.tmp" not in diff
    assert "zzz_after_cap_9.tmp" not in diff
