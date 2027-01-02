from __future__ import annotations

import fcntl
import os
import stat
import time
from typing import IO, TYPE_CHECKING, Final

from loguru import logger

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.process.lock_file import open_lock_file
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

IN_USE_FILENAME: Final = ".in-use"
SWEEP_SECONDS: Final = 0.5
_HOLD_ATTEMPTS: Final = 10


def hold_snapshot(folder: Path) -> IO[str]:
    handle = _hold(folder)
    for _ in range(_HOLD_ATTEMPTS):
        if _is_in(folder, handle):
            break
        handle.close()
        handle = _hold(folder)
    return handle


def _open_mark(folder: Path) -> IO[str]:
    return os.fdopen(
        open_lock_file(folder / IN_USE_FILENAME, os.O_RDWR | os.O_CREAT), encoding="utf-8"
    )


def _hold(folder: Path) -> IO[str]:
    folder.mkdir(parents=True, exist_ok=True)
    handle = _open_mark(folder)
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
    except OSError as exc:
        logger.debug("The snapshot folder {} could not be marked as in use: {}", folder, exc)
    return handle


def _is_in(folder: Path, handle: IO[str]) -> bool:
    try:
        return os.path.samestat(os.fstat(handle.fileno()), (folder / IN_USE_FILENAME).stat())
    except OSError:
        return False


def _is_old_and_only_holds_files(folder: Path, cutoff: float) -> bool:
    found = folder.lstat()
    if not stat.S_ISDIR(found.st_mode) or found.st_mtime >= cutoff:
        return False
    inside = [place.lstat() for place in DEFAULT_FILE_BACKEND.glob(folder, "*")]
    return all(stat.S_ISREG(each.st_mode) and each.st_mtime < cutoff for each in inside)


def _remove_unless_in_use(folder: Path) -> None:
    with _open_mark(folder) as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        FsWorkspace(folder.parent).delete(folder.name, recursive=True)


def sweep_snapshot_folders(
    root: Path,
    *,
    max_age_seconds: float,
    now: Callable[[], float] = time.time,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    if root.is_symlink() or not root.is_dir():
        return 0
    folders = DEFAULT_FILE_BACKEND.glob(root, "*")
    cutoff = now() - max_age_seconds
    deadline = monotonic() + SWEEP_SECONDS
    removed = 0
    for folder in folders:
        if monotonic() >= deadline:
            break
        try:
            if not _is_old_and_only_holds_files(folder, cutoff):
                continue
            _remove_unless_in_use(folder)
        except OSError as exc:
            logger.debug("The snapshot folder {} was kept: {}", folder, exc)
            continue
        removed += 1
    return removed


__all__ = ["IN_USE_FILENAME", "SWEEP_SECONDS", "hold_snapshot", "sweep_snapshot_folders"]
