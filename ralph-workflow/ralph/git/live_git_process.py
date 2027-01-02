from __future__ import annotations

import os
import shlex
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

import psutil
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
_LOCKS_OF_ONE_WORKTREE: Final = (
    "index.lock",
    "HEAD.lock",
    "CHERRY_PICK_HEAD.lock",
    "AUTO_MERGE.lock",
    "REBASE_HEAD.lock",
    "rebase-merge/git-rebase-todo.lock",
    "rebase-merge/author-script.lock",
    "rebase-merge/message.lock",
    "rebase-merge/stopped-sha.lock",
)
_SECOND_LOOK_AFTER_SECONDS: Final = 2.0
_CLOCK_TOLERANCE_SECONDS: Final = 0.1
_NANOSECONDS: Final = 1_000_000_000


def _targets_worktree(process: psutil.Process, places: set[Path]) -> bool:
    folders = [Path(process.cwd()).resolve()]
    env = process.environ()
    paths = [env[key] for key in ("GIT_DIR", "GIT_WORK_TREE") if key in env]
    args = iter(process.cmdline()[1:])
    for arg in args:
        if arg == "-C":
            folders.append((folders[-1] / next(args, "")).resolve())
        elif arg in {"--git-dir", "--work-tree"}:
            paths.append(next(args, ""))
        elif arg.startswith(("--git-dir=", "--work-tree=")):
            paths.append(arg.split("=", 1)[1])
    reached = [*folders, *((folder / path).resolve() for folder in folders for path in paths)]
    return any(target.is_relative_to(place) for target in reached for place in places)


def _mac_git_may_be_at_work(root: Path, git_dir: Path) -> bool:
    try:
        places = {root.resolve(), git_dir.resolve()}
        for process in psutil.process_iter():
            try:
                name = process.name().lower().lstrip(".")
                if (
                    (name == "git" or name.startswith("git-"))
                    and process.status() != psutil.STATUS_ZOMBIE
                    and _targets_worktree(process, places)
                ):
                    return True
            except psutil.NoSuchProcess:
                continue
    except (psutil.Error, OSError, ValueError):
        return True
    return False


def git_may_be_at_work(root: Path, git_dir: Path, *, proc_root: Path = _PROC) -> bool:
    if sys.platform == "darwin" and proc_root == _PROC:
        return _mac_git_may_be_at_work(root, git_dir)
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
        if not (lock := git_dir / name).is_symlink()
        and (identity := lock_identity(lock)) is not None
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
    left = [
        str(lock)
        for folder in (git_dir, git_dir / "rebase-merge")
        for lock in sorted(folder.glob("*.lock"))
        if not lock.name.startswith("ralph-")
    ]
    if not left:
        return ""
    return (
        "git also left a lock behind. If no git program works in this folder, first delete "
        f"{' and '.join(left)}. `rm {shlex.join(left)}` does that. "
    )


def _start_of_this_process(proc_root: Path) -> float:
    if sys.platform == "darwin" and proc_root == _PROC:
        try:
            return psutil.Process().create_time()
        except (psutil.Error, OSError):
            return 0.0
    started = start_ticks_of(os.getpid(), proc_root)
    now = boot_ticks_now(proc_root)
    if started is None or now is None:
        return 0.0
    return time.time() - (now - started) / os.sysconf("SC_CLK_TCK")
