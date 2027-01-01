from __future__ import annotations

import os
import shutil
import stat
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Final

import psutil

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.process.owner_stamp import (
    drop_owner_record_of_a_vanished_dir,
    drop_owner_stamp,
    owner_is_alive,
    owner_shares_our_process_ids,
    parsed_owner,
    read_owner_stamp,
    read_owner_start,
    remove_old_empty_folder,
    stamp_is_of_this_folder,
    stamp_owner,
    stamp_owner_namespace,
)
from ralph.process.run_processes import termination_signals_ignored

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ["owned_shard_root", "remove_shard_roots_of_dead_runs"]

_ABANDONED_SHARD_ROOT_AGE_SECONDS: Final = 6 * 60 * 60


def _shard_roots_parent() -> Path:
    return Path(tempfile.gettempdir()) / "ralph-pytest-shards"


def _is_own_directory(root: Path) -> bool:
    status = root.lstat()
    return stat.S_ISDIR(status.st_mode) and status.st_uid == os.getuid()


def _newest_activity(root: Path) -> float:
    return max(entry.stat().st_mtime for entry in (root, *root.iterdir()))


def _is_zombie(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except (psutil.Error, OSError):
        return False


def _works_in(process: psutil.Process, root: Path) -> bool:
    try:
        used = (process.cwd(), *process.cmdline(), *process.environ().values())
    except (psutil.Error, OSError, SystemError):
        return False
    return any(str(root) in value for value in used)


def _belongs_to_a_dead_run(root: Path, stamp: str) -> bool:
    owner = parsed_owner(stamp)
    if owner is None:
        return False
    if owner_is_alive(owner, read_owner_start(root)) and not _is_zombie(owner[0]):
        return False
    return not any(_works_in(process, root) for process in psutil.process_iter())


def _remove_shard_root(root: Path) -> None:
    shutil.rmtree(root, ignore_errors=True)
    if not DEFAULT_FILE_BACKEND.exists(root):
        drop_owner_stamp(root)


def _remove_shard_roots(parent: Path, unused_since: float | None) -> None:
    try:
        entries = list(parent.iterdir()) if _is_own_directory(parent) else []
    except OSError:
        return
    for entry in entries:
        with suppress(OSError, UnicodeError):
            if not _is_own_directory(entry):
                drop_owner_record_of_a_vanished_dir(entry)
                continue
            stamp = read_owner_stamp(entry)
            if stamp is None or parsed_owner(stamp) is None:
                if unused_since is not None:
                    remove_old_empty_folder(entry, unchanged_since=unused_since)
                continue
            if owner_shares_our_process_ids(entry):
                abandoned = _belongs_to_a_dead_run(entry, stamp)
            else:
                abandoned = unused_since is not None and _newest_activity(entry) < unused_since
            if abandoned and stamp_is_of_this_folder(entry):
                _remove_shard_root(entry)


def remove_shard_roots_of_dead_runs() -> None:
    with termination_signals_ignored():
        _remove_shard_roots(_shard_roots_parent(), None)


@contextmanager
def owned_shard_root(prefix: str) -> Iterator[Path]:
    parent = _shard_roots_parent()
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    sweep = threading.Thread(
        target=_remove_shard_roots,
        args=(parent, time.time() - _ABANDONED_SHARD_ROOT_AGE_SECONDS),
        name="ralph-shard-root-sweep",
        daemon=True,
    )
    sweep.start()
    directory = tempfile.TemporaryDirectory(prefix=prefix, dir=parent, ignore_cleanup_errors=True)
    root = Path(directory.name)
    try:
        stamp_owner_namespace(root)
        stamp_owner(root)
        yield root
    finally:
        with termination_signals_ignored():
            directory.cleanup()
            _remove_shard_root(root)
    sweep.join()
