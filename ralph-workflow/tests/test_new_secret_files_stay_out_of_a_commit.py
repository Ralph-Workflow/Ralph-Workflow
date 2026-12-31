from __future__ import annotations

import io
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from git import Repo
from rich.console import Console

from ralph.cli.commands.commit import CommitAgentResult, CommitPlumbingOptions, commit_plumbing
from ralph.display.context import make_display_context
from ralph.git.commit_review import stage_commit_changes_safely
from ralph.git.operations import has_uncommitted_changes
from ralph.mcp.artifacts.commit_message import COMMIT_MESSAGE_ARTIFACT
from ralph.pipeline.commit_executor import execute_commit_effect
from ralph.pipeline.effects import CommitEffect
from ralph.pipeline.events import PipelineEvent
from tests._support.typed_accessors import must_str

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]


def _write_all(root: Path, names: tuple[str, ...], text: str) -> None:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _write_message(root: Path, sections: str = "") -> None:
    path = root / COMMIT_MESSAGE_ARTIFACT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntype: commit\nsubject: feat: work\n---\n{sections}", encoding="utf-8")


@pytest.mark.parametrize("detached", [False, True])
def test_only_new_files_named_like_a_secret_stay_out_of_the_commit(
    tmp_git_repo: Path, detached: bool
) -> None:
    left_out = ("credentials.json", "keys/id_rsa", "server.pem")
    chosen = (".env", "id_ed25519")
    with Repo(tmp_git_repo) as repo:
        _write_all(tmp_git_repo, ("tests/fixture.pem",), "made-up")
        repo.git.add("-A")
        repo.git.commit("-q", "-m", "seed")
        if detached:
            repo.git.checkout("-q", "--detach")
        _write_all(tmp_git_repo, chosen, "made-up")
        repo.git.add("-f", "--", *chosen)
        _write_all(tmp_git_repo, (*left_out, "tests/fixture.pem", "app.py"), "made-up too")

        reported = stage_commit_changes_safely(tmp_git_repo)

        staged = must_str(repo.git.diff("--cached", "--name-only")).splitlines()
    assert sorted(staged) == sorted([*chosen, "app.py", "tests/fixture.pem"])
    assert reported == left_out
    assert all((tmp_git_repo / name).is_file() for name in left_out)


@pytest.mark.parametrize("apply", [False, True])
def test_a_change_of_only_new_secret_files_says_why_nothing_is_committed(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch, apply: bool
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    _write_all(tmp_git_repo, tuple(f"{i:02}.pem" for i in range(12)), "made-up")
    output = io.StringIO()

    with patch(
        "ralph.cli.commands.commit._generate_commit_message_with_chain",
        return_value=CommitAgentResult(message=None),
    ) as asked:
        code = commit_plumbing(
            options=CommitPlumbingOptions(generate_commit=apply, generate_commit_msg=not apply),
            display_context=make_display_context(
                console=Console(file=output, width=1000, force_terminal=False)
            ),
        )

    assert code == 1
    asked.assert_not_called()
    assert "Nothing else to commit. Left out of the commit" in output.getvalue()
    assert "09.pem and 2 more. Add it to `.gitignore`" in output.getvalue()


def test_a_new_folder_with_keys_and_other_files_is_committed_without_the_keys(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_git_repo)
    keys = tuple(f"certs/{i}.pem" for i in range(3))
    _write_all(tmp_git_repo, (*keys, "certs/README.md", "certs/use.py"), "made-up")

    message = "feat: use the certificates"
    with (
        patch(
            "ralph.cli.commands.commit._generate_commit_message_with_chain",
            return_value=CommitAgentResult(message=message),
        ),
        patch("ralph.cli.commands.commit.read_commit_message_artifact", return_value=message),
        patch("ralph.cli.commands.commit.commit_receipt_matches_changed_files", return_value=True),
    ):
        code = commit_plumbing(
            options=CommitPlumbingOptions(generate_commit=True),
            display_context=make_display_context(),
        )

    with Repo(tmp_git_repo) as repo:
        committed = must_str(repo.git.show("--name-only", "--format=", "HEAD")).splitlines()
    assert code == 0
    assert committed == ["certs/README.md", "certs/use.py"]


@pytest.mark.parametrize(
    ("key", "listed"),
    [("server.pem", "server.pem"), ("certs/a.pem", "certs/a.pem"), ("certs/a.pem", "certs/")],
)
def test_a_message_that_lists_a_left_out_file_is_still_committed(
    tmp_git_repo: Path, key: str, listed: str
) -> None:
    _write_message(tmp_git_repo, f"\n## Files\n\n- [F-1] app.py\n- [F-2] {listed}\n")
    _write_all(tmp_git_repo, (key, "app.py"), "made-up")

    event = execute_commit_effect(
        CommitEffect(message_file=str(tmp_git_repo / COMMIT_MESSAGE_ARTIFACT)), tmp_git_repo
    )

    with Repo(tmp_git_repo) as repo:
        committed = must_str(repo.git.show("--name-only", "--format=", "HEAD")).splitlines()
    assert event == PipelineEvent.COMMIT_SUCCESS
    assert committed == ["app.py"]


@pytest.mark.parametrize("other_work", [(), ("app.py",)])
def test_a_pipeline_commit_without_a_review_leaves_new_secret_files_out(
    tmp_git_repo: Path, other_work: tuple[str, ...]
) -> None:
    _write_message(tmp_git_repo)
    _write_all(tmp_git_repo, ("server.pem", *other_work), "made-up")
    with Repo(tmp_git_repo) as repo:
        before = repo.head.commit.hexsha

        event = execute_commit_effect(
            CommitEffect(message_file=str(tmp_git_repo / COMMIT_MESSAGE_ARTIFACT)),
            tmp_git_repo,
            has_residual_work_fn=has_uncommitted_changes,
        )

        committed = must_str(repo.git.diff("--name-only", before, "HEAD")).splitlines()
    assert event == PipelineEvent.COMMIT_SUCCESS
    assert committed == list(other_work)
    assert (tmp_git_repo / "server.pem").is_file()
    assert not has_uncommitted_changes(tmp_git_repo)
