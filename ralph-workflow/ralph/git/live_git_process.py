from __future__ import annotations

import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._lock_proc_inspect import (
    _cmdline_targets_repo,
    _is_named_git,
    _list_pids,
    _pid_has_gitdir_environ,
    _pid_in_repo_cwd,
    _read_proc_status,
)
from ralph.git.lock_recovery import check_lock_holder, lock_identity, unlink_if_unchanged
from ralph.process.session_orphan_reaper import boot_ticks_now, start_ticks_of

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["free_left_locks", "git_may_be_at_work", "name_left_locks"]

_PROC: Final = Path("/proc")
_LOCKS_OF_ONE_WORKTREE: Final = ("index.lock", "HEAD.lock")
_SECOND_LOOK_AFTER_SECONDS: Final = 2.0
_CLOCK_TOLERANCE_SECONDS: Final = 1.0
_NANOSECONDS: Final = 1_000_000_000


def git_may_be_at_work(root: Path, git_dir: Path, *, proc_root: Path = _PROC) -> bool:
    pids = [str(pid) for pid in _list_pids(proc_root)]
    if not pids:
        return check_lock_holder(git_dir, git_dir, git_dir).verdict != "dead"
    places = {root.resolve(), git_dir.resolve()}
    return any(
        _is_named_git(proc_root, pid)
        and not _read_proc_status(proc_root / pid)[0]
        and (
            _pid_in_repo_cwd(proc_root / pid, places, git_dir.resolve()) != "not_in_repo"
            or _cmdline_targets_repo(proc_root, pid, git_dir, git_dir)
            or _pid_has_gitdir_environ(proc_root / pid, git_dir, git_dir) == "matches"
        )
        for pid in pids
    )


def free_left_locks(
    root: Path, git_dir: Path, *, sleep: Callable[[float], None], proc_root: Path = _PROC
) -> None:
    began = _start_of_this_process(proc_root)
    left = [
        (lock, identity)
        for name in _LOCKS_OF_ONE_WORKTREE
        if (identity := lock_identity(lock := git_dir / name)) is not None
        and identity.modified_ns / _NANOSECONDS < began - _CLOCK_TOLERANCE_SECONDS
    ]
    if not left or git_may_be_at_work(root, git_dir, proc_root=proc_root):
        return
    sleep(_SECOND_LOOK_AFTER_SECONDS)
    if git_may_be_at_work(root, git_dir, proc_root=proc_root):
        return
    for lock, identity in left:
        if unlink_if_unchanged(lock, identity):
            logger.warning("{} was left by a git that was killed, and is removed", lock)


def name_left_locks(git_dir: Path) -> str:
    left = [str(git_dir / name) for name in _LOCKS_OF_ONE_WORKTREE if (git_dir / name).exists()]
    if not left:
        return ""
    return (
        "git also left a lock behind. If no git program works in this folder, first delete "
        f"{' and '.join(left)}. "
    )


def _start_of_this_process(proc_root: Path) -> float:
    started = start_ticks_of(os.getpid(), proc_root)
    now = boot_ticks_now(proc_root)
    if started is None or now is None:
        return 0.0
    return time.time() - (now - started) / os.sysconf("SC_CLK_TCK")
