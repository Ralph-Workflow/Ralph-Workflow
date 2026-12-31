from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from git import Repo
from pytest import MonkeyPatch

from ralph.git import operations as operations_module
from ralph.git.commit_result import CommitCreationStatus
from ralph.git.errors import GitOperationError
from ralph.git.git_run_result import GitRunResult

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_create_commit_runs_message_hooks_and_preserves_head_when_commit_msg_aborts": (
        "Ralph commits use pure Git plumbing and never execute repository hooks "
        "(pre-commit, prepare-commit-msg, commit-msg, post-commit); replaced with "
        "proof that create_commit ignores repository hooks"
    ),
}

if TYPE_CHECKING:
    from ralph.git.subprocess_runner import GitRunOptions


def _stage_change(repo: Repo, repo_root: Path, name: str, content: str) -> None:
    path = repo_root / name
    path.write_text(content, encoding="utf-8")
    repo.index.add([name])


@pytest.mark.subprocess_e2e
def test_create_commit_cas_race_does_not_publish_candidate(
    tmp_git_repo: Path, monkeypatch: MonkeyPatch
) -> None:
    repo = Repo(tmp_git_repo)
    try:
        expected_head = repo.head.commit.hexsha
        _stage_change(repo, tmp_git_repo, "work.txt", "candidate work\n")
        original_run_git = operations_module.run_git
        advanced = False

        def racing_run_git(
            args: tuple[str, ...], *, cwd: Path, label: str, options: GitRunOptions | None = None
        ) -> GitRunResult:
            nonlocal advanced
            result = original_run_git(args, cwd=cwd, label=label, options=options)
            if label == "git-write-tree" and not advanced:
                advanced = True
                marker = tmp_git_repo / "race.txt"
                marker.write_text("concurrent\n", encoding="utf-8")
                repo.index.add(["race.txt"])
                repo.index.commit("concurrent advance")
            return result

        monkeypatch.setattr(operations_module, "run_git", racing_run_git)
        result = operations_module.create_commit(
            tmp_git_repo, "candidate", expected_head=expected_head
        )
        assert result.status is CommitCreationStatus.ALREADY_ADVANCED
        assert repo.head.commit.message.startswith("concurrent advance")
        assert not repo.git.log("--all", "--format=%s", "--grep=candidate").strip()
    finally:
        repo.close()


@pytest.mark.subprocess_e2e
def test_create_commit_cas_failure_with_unchanged_head_raises_operation_error(
    tmp_git_repo: Path, monkeypatch: MonkeyPatch
) -> None:
    repo = Repo(tmp_git_repo)
    try:
        expected_head = repo.head.commit.hexsha
        _stage_change(repo, tmp_git_repo, "work.txt", "pending work\n")
        original_run_git = operations_module.run_git

        def failed_update_ref(
            args: tuple[str, ...], *, cwd: Path, label: str, options: GitRunOptions | None = None
        ) -> GitRunResult:
            if label == "git-update-ref-cas":
                return GitRunResult(
                    args=tuple(args), returncode=1, stdout="", stderr="fatal: lock denied\n"
                )
            return original_run_git(args, cwd=cwd, label=label, options=options)

        monkeypatch.setattr(operations_module, "run_git", failed_update_ref)
        with pytest.raises(GitOperationError, match="lock denied"):
            operations_module.create_commit(tmp_git_repo, "candidate", expected_head=expected_head)
        assert repo.head.commit.hexsha == expected_head
    finally:
        repo.close()


@pytest.mark.subprocess_e2e
def test_create_commit_ignores_repository_commit_hooks_via_plumbing(
    tmp_git_repo: Path,
) -> None:
    repo = Repo(tmp_git_repo)
    try:
        hooks_dir = tmp_git_repo / ".git" / "hooks"
        sentinel = tmp_git_repo / "hook-executed"
        for hook_name in ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"):
            hook = hooks_dir / hook_name
            hook.write_text(
                f"#!/bin/sh\nprintf '%s\\n' {hook_name} >> {sentinel}\nexit 1\n",
                encoding="utf-8",
            )
            hook.chmod(0o755)
        expected_head = repo.head.commit.hexsha
        _stage_change(repo, tmp_git_repo, "work.txt", "hookless plumbing work\n")

        result = operations_module.create_commit(
            tmp_git_repo, "candidate", expected_head=expected_head
        )

        assert result.status is CommitCreationStatus.CREATED
        assert repo.head.commit.message.startswith("candidate")
        assert not sentinel.exists()
    finally:
        repo.close()


@pytest.mark.subprocess_e2e
def test_a_branch_git_could_not_name_is_never_swapped_for_another(
    tmp_git_repo: Path, monkeypatch: MonkeyPatch
) -> None:
    repo = Repo(tmp_git_repo)
    try:
        branch = repo.active_branch.name
        repo.git.branch("a-branch-at-the-same-commit")
        _stage_change(repo, tmp_git_repo, "work.txt", "pending work\n")
        original_run_git = operations_module.run_git

        def timed_out_run_git(
            args: tuple[str, ...], *, cwd: Path, label: str, options: GitRunOptions | None = None
        ) -> GitRunResult:
            if label == "git-symbolic-ref-head":
                return GitRunResult(args=("git", *args), returncode=124, stdout="", stderr="slow")
            return original_run_git(args, cwd=cwd, label=label, options=options)

        monkeypatch.setattr(operations_module, "run_git", timed_out_run_git)
        with pytest.raises(GitOperationError, match=r"which branch HEAD is on.*slow"):
            operations_module.create_commit(
                tmp_git_repo, "candidate", expected_head=repo.head.commit.hexsha
            )
        assert repo.active_branch.name == branch
        assert not repo.git.log("--all", "--format=%s", "--grep=candidate").strip()
    finally:
        repo.close()
