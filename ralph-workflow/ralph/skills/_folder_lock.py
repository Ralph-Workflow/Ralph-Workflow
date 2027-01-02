from __future__ import annotations

import fcntl
import os
import time
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Final

from ralph.process.lock_file import open_lock_file

if TYPE_CHECKING:
    from collections.abc import Iterator

CACHE_FILE_NAME = "skill-updates.json"
PUBLICATION_LOCK_NAME = "skill-publish.lock"
EXPLICIT_INSTALL_WAIT_SECONDS: Final = 10.0
_POLL_SECONDS: Final = 0.02


class FolderLock(StrEnum):
    HELD = "held"
    BUSY = "busy"
    UNAVAILABLE = "unavailable"


def attempt_cache_path() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    return (Path(xdg) if xdg else Path.home() / ".cache") / "ralph-workflow" / CACHE_FILE_NAME


def publication_lock_path() -> Path:
    return attempt_cache_path().parent / PUBLICATION_LOCK_NAME


def _opened(path: Path) -> int | None:
    try:
        if path.is_dir():
            return open_lock_file(path, os.O_RDONLY)
        path.parent.mkdir(parents=True, exist_ok=True)
        return open_lock_file(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return None


def _locked(descriptor: int, wait_seconds: float) -> FolderLock:
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return FolderLock.BUSY
            Event().wait(_POLL_SECONDS)
        except OSError:
            return FolderLock.UNAVAILABLE
        else:
            return FolderLock.HELD


@contextmanager
def skill_folders_lock(path: Path, *, wait_seconds: float = 0.0) -> Iterator[FolderLock]:
    descriptor = _opened(path)
    try:
        yield (FolderLock.UNAVAILABLE if descriptor is None else _locked(descriptor, wait_seconds))
    finally:
        if descriptor is not None:
            os.close(descriptor)


__all__ = [
    "CACHE_FILE_NAME",
    "EXPLICIT_INSTALL_WAIT_SECONDS",
    "PUBLICATION_LOCK_NAME",
    "FolderLock",
    "attempt_cache_path",
    "publication_lock_path",
    "skill_folders_lock",
]
