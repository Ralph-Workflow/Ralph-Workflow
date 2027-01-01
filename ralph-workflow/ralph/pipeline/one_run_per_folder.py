from __future__ import annotations

import os
import sys
import time
from contextlib import contextmanager, suppress
from datetime import datetime
from threading import Event
from typing import TYPE_CHECKING

from ralph.git._lock_paths import find_git_dirs
from ralph.git._own_repository import not_the_own_repository
from ralph.git._worktree_lease import lease_fd_owns_path
from ralph.pipeline import checkpoint
from ralph.process.lock_file import open_lock_file

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

EXIT_FOLDER_IN_USE = 3
RUN_LOCK_NAME = "ralph-run"
WAIT_SECONDS = 10.0
_POLL_SECONDS = 0.1
_WINDOWS_LOCK_OFFSET = 4096


class _ThisRun:
    lock: int | None = None


def _let_go_in_a_forked_child() -> None:
    if _ThisRun.lock is not None:
        with suppress(OSError):
            os.close(_ThisRun.lock)
        _ThisRun.lock = None


if sys.platform != "win32":
    os.register_at_fork(after_in_child=_let_go_in_a_forked_child)


def _lock(descriptor: int) -> bool:
    try:
        if sys.platform == "win32":
            os.lseek(descriptor, _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        return False
    return True


def _leave_note(descriptor: int) -> None:
    started = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    with suppress(OSError):
        os.ftruncate(descriptor, 0)
        os.lseek(descriptor, 0, os.SEEK_SET)
        os.write(descriptor, f"{os.getpid()}\n{started}\n".encode())


def _take(path: Path) -> int | None:
    descriptor = open_lock_file(path, os.O_RDWR | os.O_CREAT)
    taken = False
    try:
        taken = _lock(descriptor) and lease_fd_owns_path(descriptor, path)
        if taken:
            _ThisRun.lock = descriptor
            _leave_note(descriptor)
    finally:
        if not taken:
            os.close(descriptor)
    return descriptor if taken else None


def holds_the_run_lock_of(folder: Path) -> bool:
    path = _lock_file(folder)
    return (
        path is not None and _ThisRun.lock is not None and lease_fd_owns_path(_ThisRun.lock, path)
    )


def _let_go(descriptor: int) -> None:
    _ThisRun.lock = None
    os.close(descriptor)


def _wait_for(path: Path, say: Callable[[str], None]) -> int | None:
    descriptor = _take(path)
    if descriptor is not None:
        return descriptor
    say(
        "Another Ralph Workflow run is still using this folder. "
        f"Waiting up to {WAIT_SECONDS:.0f} seconds for it to end."
    )
    deadline = time.monotonic() + WAIT_SECONDS
    never = Event()
    while descriptor is None and time.monotonic() < deadline:
        never.wait(_POLL_SECONDS)
        descriptor = _take(path)
    return descriptor


def _holder(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    expected = 2
    if len(lines) != expected:
        return "its process id could not be read"
    return f"process {lines[0]}, started {lines[1]}"


def _phase(folder: Path) -> str:
    try:
        state = checkpoint.load(checkpoint.run_state_path(folder))
    except (OSError, ValueError, checkpoint.CheckpointRetiredPhaseError):
        return ""
    return "" if state is None else f", last saved phase {state.phase}"


def _lock_file(folder: Path) -> Path | None:
    git_dirs = None if not_the_own_repository(folder) else find_git_dirs(folder)
    return None if git_dirs is None else git_dirs[0] / RUN_LOCK_NAME


@contextmanager
def only_run_in(folder: Path, say: Callable[[str], None]) -> Iterator[bool]:
    try:
        path = _lock_file(folder)
        descriptor = None if path is None else _wait_for(path, say)
    except OSError as exc:
        path = None
        say(
            f"Could not lock {folder} ({exc.strerror or exc}). This run starts anyway. "
            "Make sure that no other Ralph Workflow run is working in this folder."
        )
    if path is None:
        yield True
        return
    if descriptor is None:
        say(
            f"Another Ralph Workflow run is working in {folder}: "
            f"{_holder(path)}{_phase(folder)}. Only one run per folder is possible, "
            "so this one stops here and has changed nothing. Go on in the other run, or end it "
            "first and then start again. If you have just stopped it, it may still be shutting "
            "down; start again in a moment. To work in parallel, start in a second worktree "
            "(git worktree add)."
        )
        yield False
        return
    try:
        yield True
    finally:
        _let_go(descriptor)


@contextmanager
def no_run_in(folder: Path, say: Callable[[str], None]) -> Iterator[bool]:
    descriptor = None
    try:
        path = _lock_file(folder)
        descriptor = None if path is None else _take(path)
        reason = "it has no git folder of its own" if path is None else ""
    except OSError as exc:
        path, reason = None, exc.strerror or str(exc)
    if path is None:
        say(f"Could not check whether a Ralph Workflow run is working in {folder} ({reason}).")
    elif descriptor is None:
        say(
            f"A Ralph Workflow run is working in {folder}: {_holder(path)}{_phase(folder)}. "
            "End that run first."
        )
    try:
        yield descriptor is not None
    finally:
        if descriptor is not None:
            _let_go(descriptor)


__all__ = [
    "EXIT_FOLDER_IN_USE",
    "RUN_LOCK_NAME",
    "WAIT_SECONDS",
    "holds_the_run_lock_of",
    "no_run_in",
    "only_run_in",
]
