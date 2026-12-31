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


_POLICY = "docs/ralph-workflow-policy/verification-policy.md"


def _publish(repo_root: Path) -> None:
    remote = repo_root.parent / f"{repo_root.name}-origin.git"
    Repo.init(str(remote), bare=True).close()
    repo = Repo(repo_root)
    try:
        repo.git.remote("add", "origin", str(remote))
        repo.git.push("origin", "HEAD:refs/heads/main")
    finally:
        repo.close()


def _agent_commits(repo_root: Path, rel_path: str, text: str) -> None:
    path = repo_root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    repo = Repo(repo_root)
    try:
        repo.git.add(rel_path)
        repo.git.commit("-m", "fix(spec): agent committed this itself")
    finally:
        repo.close()


def test_a_policy_change_the_agent_committed_itself_is_still_reviewed(
    tmp_git_repo: Path,
) -> None:
    _tracked(tmp_git_repo, _POLICY, "# Verification policy\n")
    _publish(tmp_git_repo)
    _agent_commits(
        tmp_git_repo, _POLICY, "# Verification policy\n\nPassed at 2026-11-28T01:19:21.697Z.\n"
    )
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert len(events) == 1
    event = events[0]
    assert isinstance(event, CommitReviewRejected)
    assert event.hard is True
    assert "2026-11-28T01:19:21.697Z" in event.reason


def test_an_agent_commit_is_folded_back_into_the_reviewed_proposal(tmp_git_repo: Path) -> None:
    _tracked(tmp_git_repo, "app/console.ts", "export const step = 1;\n")
    _publish(tmp_git_repo)
    repo = Repo(tmp_git_repo)
    try:
        published = repo.head.commit.hexsha
    finally:
        repo.close()
    _agent_commits(tmp_git_repo, "app/console.ts", "export const step = 2;\n")
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    repo = Repo(tmp_git_repo)
    try:
        head = repo.head.commit.hexsha
    finally:
        repo.close()
    assert [type(event) for event in events] == [CommitReviewApproved]
    assert head == published
    assert (tmp_git_repo / "app/console.ts").read_text(
        encoding="utf-8"
    ) == "export const step = 2;\n"


def test_folding_in_a_directory_git_cannot_run_in_changes_nothing(tmp_path: Path) -> None:
    from ralph.phases.agent_commit_fold import fold_agent_commits

    assert fold_agent_commits(tmp_path / "missing-worktree") == 0
