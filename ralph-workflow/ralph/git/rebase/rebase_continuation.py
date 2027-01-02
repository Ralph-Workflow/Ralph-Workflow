from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from git import GitCommandError, InvalidGitRepositoryError, Repo

from ralph._typed_attrs import read_attr
from ralph.git._held_back_state import worktree_git_dir
from ralph.git.agent_state import drop_agent_state_of_neither_side
from ralph.git.errors import GitOperationError
from ralph.git.hardening import PINNED_CONFIG_ARGS, scrub_git_env
from ralph.git.merge import observe_unmerged_paths
from ralph.git.operation_snapshot import OperationState, observe_operation_state
from ralph.git.operations import find_repo_root
from ralph.git.rebase._conflict_remaining_error import ConflictRemainingError
from ralph.git.rebase._empty_replay_error import EmptyReplayError
from ralph.git.rebase._no_rebase_in_progress_error import NoRebaseInProgressError
from ralph.git.rebase._rebase_continuation_error import RebaseContinuationError
from ralph.git.rebase._rebase_verification_error import RebaseVerificationError
from ralph.git.rebase.finished_rebase import finished_rebase, way_out_of_finished_rebase
from ralph.git.rebase.half_started_rebase import (
    half_started_rebase,
    way_out_of_half_started_rebase,
)
from ralph.git.rebase.rebase import is_empty_rebase_stop
from ralph.git.rebase.set_aside import unstaged_changes, unstaged_changes_set_aside
from ralph.git.rebase.unapplied_pick import unapplied_pick, way_out_of_unapplied_pick
from ralph.git.subprocess_runner import GitRunOptions, run_git

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "ConflictRemainingError",
    "EmptyReplayError",
    "NoRebaseInProgressError",
    "RebaseContinuationError",
    "RebaseVerificationError",
    "continue_rebase",
    "continue_rebase_at",
    "rebase_in_progress",
    "rebase_in_progress_at",
    "verify_rebase_completed",
    "verify_rebase_completed_at",
]

REBASE_STATE_DIRS: Sequence[str] = ("rebase-apply", "rebase-merge")

_REBASE_INDICATORS: Sequence[str] = REBASE_STATE_DIRS
_MAX_EMPTY_SKIP_ATTEMPTS: int = 20


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_EDITOR"] = ":"
    env["EDITOR"] = ":"
    env["VISUAL"] = ":"
    env["GIT_SEQUENCE_EDITOR"] = ":"
    return env


def _open_repo(repo_root: Path | str) -> Repo:
    try:
        return Repo(repo_root)
    except InvalidGitRepositoryError as exc:
        raise RebaseContinuationError("Repository root is invalid or not a git repository") from exc


def _resolve_repo_root(repo_root: Path | str | None = None) -> Path:
    if repo_root:
        return Path(repo_root)
    try:
        return find_repo_root()
    except GitOperationError as exc:
        raise RebaseContinuationError("Unable to locate git repository") from exc


def _git_dir(repo: Repo) -> Path:
    git_dir = repo.git_dir
    if not git_dir:
        raise RebaseContinuationError("Git directory could not be determined")
    return Path(git_dir)


def _rebase_in_progress_impl(repo: Repo) -> bool:
    git_dir = _git_dir(repo)
    return any((git_dir / indicator).exists() for indicator in _REBASE_INDICATORS)


def _repo_root_path(repo: Repo) -> Path:
    if repo.working_tree_dir:
        return Path(repo.working_tree_dir)
    return _git_dir(repo).parent


def _has_index_conflicts(repo: Repo) -> bool:
    observed = observe_unmerged_paths(_repo_root_path(repo))
    if not observed.query_ok:
        raise RebaseContinuationError("Unable to inspect git index")
    return bool(observed.paths)


def rebase_in_progress_at(repo_root: Path | str) -> bool:
    return observe_operation_state(repo_root) is OperationState.REBASE_PAUSED


def rebase_in_progress(repo_root: Path | str | None = None) -> bool:
    path = _resolve_repo_root(repo_root)
    return rebase_in_progress_at(path)


def verify_rebase_completed_at(repo_root: Path | str, upstream_branch: str) -> bool:
    repo = open_repo(repo_root)
    try:
        if rebase_in_progress_at(repo_root):
            return False

        try:
            if has_index_conflicts(repo):
                return False
        except RebaseContinuationError as exc:
            raise RebaseVerificationError("Unable to inspect index for conflicts") from exc

        if repo.head.is_detached:
            raise RebaseVerificationError("Repository HEAD is detached")

        try:
            _ = repo.commit(upstream_branch)
        except (GitCommandError, ValueError) as exc:
            raise RebaseVerificationError("Upstream branch is invalid") from exc

        return head_is_descendant(repo_root, upstream_branch)
    finally:
        _close_repo(repo)


def verify_rebase_completed(upstream_branch: str, repo_root: Path | str | None = None) -> bool:
    path = _resolve_repo_root(repo_root)
    return verify_rebase_completed_at(path, upstream_branch)


_UNSTAGED_BLOCK_MARKER = "mark them as resolved using git add"


def _blocked_by_unstaged_changes(stderr: str, stdout: str) -> bool:
    return _UNSTAGED_BLOCK_MARKER in f"{stderr}\n{stdout}"


def continue_rebase_at(repo_root: Path | str, *, skip_empty: bool = True) -> None:
    try:
        _continue_rebase_once(repo_root, skip_empty=skip_empty)
    except RebaseContinuationError as exc:
        if not _blocked_by_unstaged_changes(str(exc), "") or not rebase_in_progress_at(repo_root):
            raise
        changes = unstaged_changes(Path(repo_root))
        if not changes:
            raise
        with unstaged_changes_set_aside(Path(repo_root), changes):
            _continue_rebase_once(repo_root, skip_empty=skip_empty)


def _refuse_to_leave_commits_out(root: Path) -> None:
    half = half_started_rebase(root)
    if half is not None:
        raise RebaseContinuationError(way_out_of_half_started_rebase(half))
    finished = finished_rebase(root)
    if finished is not None:
        raise RebaseContinuationError(way_out_of_finished_rebase(finished))
    pick = unapplied_pick(root)
    if pick is not None:
        raise RebaseContinuationError(way_out_of_unapplied_pick(pick))


def _next_step(root: Path, detail: str) -> str:
    git_dir = worktree_git_dir(root)
    if git_dir is None or "empty commit message" not in detail:
        return ""
    message = shlex.quote(str(git_dir.resolve() / "rebase-merge/message"))
    return (
        f". `git log -1 --format=%B REBASE_HEAD > {message}` brings the message of the original "
        "commit back, and Ralph then goes on with the rebase"
    )


def _continue_rebase_once(repo_root: Path | str, *, skip_empty: bool = True) -> None:
    repo = open_repo(repo_root)
    try:
        if not rebase_in_progress_at(repo_root):
            raise NoRebaseInProgressError("No rebase in progress")

        if has_index_conflicts(repo):
            raise ConflictRemainingError("Conflicts still exist in the index")
    finally:
        _close_repo(repo)
    _refuse_to_leave_commits_out(Path(repo_root))
    drop_agent_state_of_neither_side(repo_root)

    try:
        run_git(
            [*PINNED_CONFIG_ARGS, "rebase", "--continue"],
            cwd=Path(repo_root),
            label="git-rebase:continue",
            options=GitRunOptions(env=scrub_git_env(_git_env()), check=True),
        )
    except subprocess.CalledProcessError as exc:
        raw_stderr: object = exc.stderr
        raw_stdout: object = exc.stdout
        stderr = raw_stderr if isinstance(raw_stderr, str) else ""
        stdout = raw_stdout if isinstance(raw_stdout, str) else ""
        if not is_empty_rebase_stop(stderr, stdout) or not rebase_in_progress_at(repo_root):
            detail = stderr.strip() or stdout.strip() or str(exc)
            raise RebaseContinuationError(
                f"Failed to continue rebase: {detail}{_next_step(Path(repo_root), detail)}"
            ) from exc
        if not skip_empty:
            raise EmptyReplayError(
                "The replayed commit is empty after resolution; skipping it would "
                "drop it from history"
            ) from exc

        for _ in range(_MAX_EMPTY_SKIP_ATTEMPTS):
            skipped = run_git(
                [*PINNED_CONFIG_ARGS, "rebase", "--skip"],
                cwd=Path(repo_root),
                label="git-rebase:skip",
                options=GitRunOptions(env=scrub_git_env(_git_env())),
            )
            if not rebase_in_progress_at(repo_root):
                return
            if skipped.returncode != 0 and not is_empty_rebase_stop(skipped.stderr, skipped.stdout):
                detail = (
                    skipped.stderr.strip() or skipped.stdout.strip() or "git rebase --skip failed"
                )
                raise RebaseContinuationError(f"Failed to continue rebase: {detail}") from exc
            try:
                run_git(
                    [*PINNED_CONFIG_ARGS, "rebase", "--continue"],
                    cwd=Path(repo_root),
                    label="git-rebase:continue",
                    options=GitRunOptions(env=scrub_git_env(_git_env()), check=True),
                )
            except subprocess.CalledProcessError as next_exc:
                raw_next_stderr: object = next_exc.stderr
                raw_next_stdout: object = next_exc.stdout
                next_stderr = raw_next_stderr if isinstance(raw_next_stderr, str) else ""
                next_stdout = raw_next_stdout if isinstance(raw_next_stdout, str) else ""
                if not is_empty_rebase_stop(next_stderr, next_stdout):
                    detail = next_stderr.strip() or next_stdout.strip() or str(next_exc)
                    raise RebaseContinuationError(
                        f"Failed to continue rebase: {detail}"
                    ) from next_exc
                if not rebase_in_progress_at(repo_root):
                    return
            else:
                return

        raise RebaseContinuationError(
            "Failed to continue rebase: empty commit skip limit exceeded"
        ) from exc


def continue_rebase(repo_root: Path | str | None = None) -> None:
    path = _resolve_repo_root(repo_root)
    continue_rebase_at(path)


def _head_is_descendant(repo_root: Path | str, upstream_branch: str) -> bool:
    repo_root_path = Path(repo_root)
    result = run_git(
        ["merge-base", "--is-ancestor", upstream_branch, "HEAD"],
        cwd=repo_root_path,
        label="git-rebase:merge-base",
        options=GitRunOptions(env=_git_env()),
    )
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    raise RebaseVerificationError(
        f"git merge-base failed: {result.stderr.strip() or result.stdout.strip()}"
    )


def _close_repo(repo: Repo) -> None:
    close: object = read_attr(repo, "close", None)
    if callable(close):
        close()


open_repo = _open_repo
rebase_in_progress_impl = _rebase_in_progress_impl
has_index_conflicts = _has_index_conflicts
head_is_descendant = _head_is_descendant
