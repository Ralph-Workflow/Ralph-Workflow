from __future__ import annotations

from pathlib import Path

import pytest
from git import Repo

from ralph.config.bootstrap import auto_seed_default_git_exclude, auto_seed_default_gitignore
from ralph.git.commit_review import untrack_engine_internal_files
from ralph.git.proposal_seal import seal_pending
from ralph.phases import PhaseContext
from ralph.phases.commit_review import (
    CommitReviewApproved,
    CommitReviewRejected,
    handle_commit_review_phase,
    is_log_or_checkpoint_of_ralph,
)
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.workspace.fs import FsWorkspace

pytestmark = [pytest.mark.timeout_seconds(5), pytest.mark.subprocess_e2e]

_ARTIFACT_PATH = ".agent/artifacts/commit_review.md"
RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_an_approved_proposal_that_adds_an_inline_suppression_is_rejected": (
        "the refusal now names the line number too, so the expected text contains it"
    ),
    "test_one_rejection_names_every_reason": (
        "the refusal now names the line number too, so the expected text contains it"
    ),
}


def _approve(repo_root: Path) -> None:
    untrack_engine_internal_files(repo_root, is_log_or_checkpoint_of_ralph)
    auto_seed_default_gitignore(repo_root)
    auto_seed_default_git_exclude(repo_root)
    tree_sha = seal_pending(repo_root, "run", 1).tree_sha
    path = repo_root / _ARTIFACT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: commit_review\nverdict: approve\ntree_sha: {tree_sha}\n---\n",
        encoding="utf-8",
    )


def _run_phase(repo_root: Path) -> list[object]:
    context = PhaseContext.construct(
        workspace=FsWorkspace(repo_root),
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    return handle_commit_review_phase(effect, context)


def _tracked(repo_root: Path, rel_path: str, text: str) -> Path:
    path = repo_root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    repo = Repo(repo_root)
    try:
        repo.index.add([rel_path])
        repo.index.commit(f"track {rel_path}")
    finally:
        repo.close()
    return path


def test_an_approved_proposal_that_adds_an_inline_suppression_is_rejected(
    tmp_git_repo: Path,
) -> None:
    source = _tracked(tmp_git_repo, "src/app.ts", "export const a = 1;\n")
    source.write_text("// @ts-ignore\nexport const a: number = 'x';\n", encoding="utf-8")
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert len(events) == 1
    event = events[0]
    assert isinstance(event, CommitReviewRejected)
    assert event.hard is True
    assert event.fixable_in_place is True
    assert "src/app.ts:1: // @ts-ignore" in event.reason
    assert "generated" in event.reason
    assert event.note == "adds lint suppressions"


def test_an_approved_proposal_with_a_file_that_is_too_large_is_sent_back_with_the_way_out(
    tmp_git_repo: Path,
) -> None:
    (tmp_git_repo / "demo.glb").write_bytes(b"\0" * 1_000_001)
    _approve(tmp_git_repo)

    [event] = _run_phase(tmp_git_repo)

    assert isinstance(event, CommitReviewRejected)
    assert "'demo.glb' (1,000,001 bytes), limit 1,000,000 bytes" in event.note
    assert "Only the user may raise the limit" in event.reason
    assert "binary_size_limit" not in event.reason


def test_an_approved_proposal_without_a_bypass_is_still_approved(tmp_git_repo: Path) -> None:
    source = _tracked(tmp_git_repo, "src/app.ts", "export const a = 1;\n")
    source.write_text("export const a = 2;\n", encoding="utf-8")
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert [type(event) for event in events] == [CommitReviewApproved]


def test_a_detector_and_a_newly_enabled_threshold_are_approved(tmp_git_repo: Path) -> None:
    config = _tracked(
        tmp_git_repo, ".rubocop.yml", "inherit_gem:\n  rubocop-rails-omakase: rubocop.yml\n"
    )
    config.write_text(
        config.read_text(encoding="utf-8")
        + "\nMetrics/ClassLength:\n  Enabled: true\n  Max: 500\n",
        encoding="utf-8",
    )
    detector = _tracked(tmp_git_repo, "script/audit.py", "import re\n")
    detector.write_text('import re\n\nBAD = re.compile(r"eslint-disable")\n', encoding="utf-8")
    _approve(tmp_git_repo)

    assert [type(event) for event in _run_phase(tmp_git_repo)] == [CommitReviewApproved]


def test_one_rejection_names_every_reason(tmp_git_repo: Path) -> None:
    source = _tracked(tmp_git_repo, "src/app.ts", "export const a = 1;\n")
    source.write_text("// @ts-ignore\nexport const a: number = 'x';\n", encoding="utf-8")
    (tmp_git_repo / "src/keys.py").write_text(
        'KEY = "' + "AKIA" + "Q3EGRZ7XK2MPLW5T" + '"\n', encoding="utf-8"
    )
    _approve(tmp_git_repo)

    (event,) = _run_phase(tmp_git_repo)

    assert isinstance(event, CommitReviewRejected)
    assert "secret at 'src/keys.py'" in event.reason
    assert "src/app.ts:1: // @ts-ignore" in event.reason
