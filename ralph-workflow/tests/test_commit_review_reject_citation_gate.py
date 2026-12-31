from __future__ import annotations

from pathlib import Path

import pytest
from git import Repo

from ralph.config.bootstrap import auto_seed_default_git_exclude, auto_seed_default_gitignore
from ralph.git.commit_review import untrack_engine_internal_files
from ralph.git.proposal_seal import seal_pending
from ralph.phases import PhaseContext
from ralph.phases.commit_review import (
    CommitReviewGateFailed,
    CommitReviewRejected,
    handle_commit_review_phase,
    is_log_or_checkpoint_of_ralph,
)
from ralph.phases.required_artifacts import retry_hint_path
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.workspace.fs import FsWorkspace

pytestmark = pytest.mark.timeout_seconds(5)

_ARTIFACT_PATH = ".agent/artifacts/commit_review.md"

_FABRICATED_REASONS = (
    "src/app.py and 999 binary files were damaged",
    "src/app.py and README.md were deleted",
    "outside/src/app.py was deleted",
    "src/app.py and 1 added file were damaged",
    "src/app.py was modified and Makefile was deleted",
    "src/app.py and 999 secret files were damaged",
    "src/app.py and 999 paths were damaged",
    "src/app.py; 999 deletions",
    "src/app.py and 999 entries were damaged",
    "src/app.py, 999 changes",
    "src/app.py, 999 lines",
    "src/app.py, 999 items",
    "src/app.py, 999 paths deleted",
    "src/app.py and 999 modifications",
    "src/app.py modified; deleted files: 999",
    "src/app.py modified; nine deleted files",
)


def _write_reject_artifact(
    workspace: FsWorkspace, reason: str, tree_sha: str | None = None
) -> None:
    repo_root = Path(workspace.root)
    if tree_sha is None:
        untrack_engine_internal_files(repo_root, is_log_or_checkpoint_of_ralph)
        auto_seed_default_gitignore(repo_root)
        auto_seed_default_git_exclude(repo_root)
        tree_sha = seal_pending(repo_root, "run", 1).tree_sha
    path = repo_root / _ARTIFACT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "---",
                "type: commit_review",
                "verdict: reject",
                f"tree_sha: {tree_sha}",
                "---",
                "",
                "## Reason",
                f"- [R1] {reason}",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _run_phase(workspace: FsWorkspace) -> list[object]:
    context = PhaseContext.construct(
        workspace=workspace,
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


def _head_sha(repo_root: Path) -> str:
    repo = Repo(repo_root)
    try:
        return str(repo.head.commit.hexsha)
    finally:
        repo.close()


def _commit_count(repo_root: Path) -> int:
    repo = Repo(repo_root)
    try:
        return sum(1 for _ in repo.iter_commits())
    finally:
        repo.close()


def _track_and_commit(repo_root: Path, paths: list[str]) -> None:
    repo = Repo(repo_root)
    try:
        repo.index.add(paths)
        repo.index.commit(f"track {', '.join(paths)}")
    finally:
        repo.close()


def test_fabricated_reject_citation_fails_the_gate_without_rolling_back(
    tmp_git_repo: Path,
) -> None:
    app_file = tmp_git_repo / "src" / "app.py"
    app_file.parent.mkdir(parents=True, exist_ok=True)
    app_file.write_text("print('hello')\n", encoding="utf-8")
    tracked_makefile = tmp_git_repo / "Makefile"
    tracked_makefile.write_text("all:\n\t@true\n", encoding="utf-8")
    _track_and_commit(tmp_git_repo, ["src/app.py", "Makefile"])
    app_file.write_text("print('changed')\n", encoding="utf-8")

    workspace = FsWorkspace(tmp_git_repo)
    auto_seed_default_gitignore(tmp_git_repo)
    auto_seed_default_git_exclude(tmp_git_repo)
    untrack_engine_internal_files(tmp_git_repo, is_log_or_checkpoint_of_ralph)
    tree_sha = seal_pending(tmp_git_repo, "run", 1).tree_sha
    head_before = _head_sha(tmp_git_repo)
    commits_before = _commit_count(tmp_git_repo)

    for fabricated_reason in _FABRICATED_REASONS:
        _write_reject_artifact(workspace, fabricated_reason, tree_sha=tree_sha)
        result = _run_phase(workspace)

        assert len(result) == 1
        event = result[0]
        assert isinstance(event, CommitReviewGateFailed)
        assert "citations could not be verified" in event.detail
        assert app_file.read_text(encoding="utf-8") == "print('changed')\n"
        assert _head_sha(tmp_git_repo) == head_before
        assert _commit_count(tmp_git_repo) == commits_before


def test_correctly_cited_reject_is_still_a_rejection(tmp_git_repo: Path) -> None:
    app_file = tmp_git_repo / "src" / "app.py"
    app_file.parent.mkdir(parents=True, exist_ok=True)
    app_file.write_text("print('hello')\n", encoding="utf-8")
    _track_and_commit(tmp_git_repo, ["src/app.py"])
    app_file.write_text("print('changed')\n", encoding="utf-8")

    workspace = FsWorkspace(tmp_git_repo)
    for valid_reason in (
        "src/app.py was corrupted by the change",
        "src/app.py and 1 modified file was damaged",
        "src/app.py and 1 modification was damaged",
    ):
        _write_reject_artifact(workspace, valid_reason)

        result = _run_phase(workspace)

        assert len(result) == 1
        event = result[0]
        assert isinstance(event, CommitReviewRejected)
        assert event.hard is False
        assert "src/app.py" in event.reason
        assert event.note == "the reviewer asked for changes"


def test_the_next_reviewer_is_told_why_the_rejection_did_not_count(tmp_git_repo: Path) -> None:
    app_file = tmp_git_repo / "src" / "app.py"
    app_file.parent.mkdir(parents=True, exist_ok=True)
    app_file.write_text("print('hello')\n", encoding="utf-8")
    _track_and_commit(tmp_git_repo, ["src/app.py"])
    app_file.write_text("print('changed')\n", encoding="utf-8")
    workspace = FsWorkspace(tmp_git_repo)
    hint_file = tmp_git_repo / retry_hint_path("development_commit_review")

    _write_reject_artifact(workspace, "src/app.py was wiped and src/gone.py was deleted")
    _run_phase(workspace)

    hint = hint_file.read_text(encoding="utf-8")
    assert "Not confirmed: src/gone.py" in hint
    assert "src/app.py was wiped and src/gone.py was deleted" in hint

    _write_reject_artifact(workspace, "src/app.py was wiped")
    result = _run_phase(workspace)

    assert isinstance(result[0], CommitReviewRejected)
    assert not hint_file.exists()
