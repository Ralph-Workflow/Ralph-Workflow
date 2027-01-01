from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Final

import psutil

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.process.session_orphan_reaper import start_ticks_of

__all__ = [
    "drop_owner_record_of_a_vanished_dir",
    "drop_owner_stamp",
    "newest_activity",
    "own_identity",
    "owner_is_alive",
    "owner_shares_our_process_ids",
    "owner_was_here_before_the_last_restart",
    "parsed_owner",
    "pid_namespace",
    "read_owner_stamp",
    "read_owner_start",
    "remove_old_empty_folder",
    "stamp_is_of_this_folder",
    "stamp_owner",
    "stamp_owner_namespace",
]

_OWNER_STAMP: Final[str] = ".ralph-owner"
_OWNER_START: Final[str] = ".ralph-owner-start"
_OWNER_NAMESPACE: Final[str] = ".ralph-owner-namespace"
_OWNER_FOLDER: Final[str] = ".ralph-owner-folder"
_MODE_OF_A_NEW_TEMP_FOLDER: Final = 0o700


def pid_namespace(*, platform: str = sys.platform) -> str | None:
    if platform != "linux":
        return platform
    try:
        boot = DEFAULT_FILE_BACKEND.read_text(Path("/proc/sys/kernel/random/boot_id")).strip()
        return f"{boot} {Path('/proc/self/ns/pid').readlink()}"
    except (OSError, UnicodeError):
        return None


def _own_stamp(pid: int) -> str:
    try:
        started = psutil.Process(pid).create_time()
    except (psutil.Error, OSError):
        started = 0.0
    return f"{pid} {started:.3f}"


def parsed_owner(stamp: str) -> tuple[int, float] | None:
    try:
        pid_text, started_text = stamp.split()
        return int(pid_text), float(started_text)
    except ValueError:
        return None


def owner_is_alive(owner: tuple[int, float], start_record: str | None) -> bool:
    pid, started = owner
    ticks = start_ticks_of(pid)
    if ticks is not None and start_record == f"{pid} {ticks}":
        return True
    try:
        return abs(psutil.Process(pid).create_time() - started) < 1.0
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, OSError):
        return True


def own_identity() -> str:
    pid = os.getpid()
    return f"{_own_stamp(pid)} {start_ticks_of(pid)} {pid_namespace()}"


def _owner_stamp_outside(directory: Path) -> Path:
    return directory.parent / f".{directory.name}{_OWNER_STAMP}"


def _owner_start_outside(directory: Path) -> Path:
    return directory.parent / f".{directory.name}{_OWNER_START}"


def _owner_namespace_outside(directory: Path) -> Path:
    return directory.parent / f".{directory.name}{_OWNER_NAMESPACE}"


def _owner_folder_outside(directory: Path) -> Path:
    return directory.parent / f".{directory.name}{_OWNER_FOLDER}"


def _inode_of_a_private_folder(directory: Path) -> str | None:
    try:
        found = directory.lstat()
    except OSError:
        return None
    private = (
        stat.S_ISDIR(found.st_mode)
        and found.st_uid == os.getuid()
        and found.st_mode & 0o777 == _MODE_OF_A_NEW_TEMP_FOLDER
    )
    return str(found.st_ino) if private else None


def stamp_is_of_this_folder(directory: Path) -> bool:
    inode = _inode_of_a_private_folder(directory)
    if inode is None:
        return False
    try:
        return _owner_folder_outside(directory).read_text(encoding="utf-8") == inode
    except FileNotFoundError:
        return True
    except (OSError, UnicodeError):
        return False


def remove_old_empty_folder(directory: Path, *, unchanged_since: float) -> bool:
    if _inode_of_a_private_folder(directory) is None:
        return False
    try:
        if directory.lstat().st_mtime >= unchanged_since:
            return False
        directory.rmdir()
    except OSError:
        return False
    drop_owner_stamp(directory)
    return True


def stamp_owner_namespace(directory: Path) -> None:
    namespace = pid_namespace()
    if namespace is not None:
        write_text_if_changed(DEFAULT_FILE_BACKEND, _owner_namespace_outside(directory), namespace)


def owner_shares_our_process_ids(directory: Path) -> bool:
    try:
        recorded = _owner_namespace_outside(directory).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return recorded == pid_namespace()


def newest_activity(directory: Path) -> float:
    return max(entry.lstat().st_mtime for entry in (directory, *directory.iterdir()))


def owner_was_here_before_the_last_restart(directory: Path) -> bool:
    try:
        recorded = _owner_namespace_outside(directory).read_text(encoding="utf-8")
    except FileNotFoundError:
        recorded = ""
    except (OSError, UnicodeError):
        return False
    ours = pid_namespace()
    if ours is None or recorded.split(" ")[0] == ours.split(" ")[0]:
        return False
    try:
        return newest_activity(directory) < psutil.boot_time()
    except (psutil.Error, OSError):
        return False


def read_owner_start(directory: Path) -> str | None:
    try:
        return _owner_start_outside(directory).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def read_owner_stamp(directory: Path) -> str | None:
    for stamp_path in (_owner_stamp_outside(directory), directory / _OWNER_STAMP):
        try:
            return stamp_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
    return None


def stamp_owner(directory: Path) -> None:
    pid = os.getpid()
    ticks = start_ticks_of(pid)
    if ticks is not None:
        write_text_if_changed(
            DEFAULT_FILE_BACKEND, _owner_start_outside(directory), f"{pid} {ticks}"
        )
    write_text_if_changed(
        DEFAULT_FILE_BACKEND, _owner_folder_outside(directory), str(directory.lstat().st_ino)
    )
    write_text_if_changed(DEFAULT_FILE_BACKEND, _owner_stamp_outside(directory), _own_stamp(pid))


def drop_owner_stamp(directory: Path) -> None:
    _owner_stamp_outside(directory).unlink(missing_ok=True)
    _owner_start_outside(directory).unlink(missing_ok=True)
    _owner_namespace_outside(directory).unlink(missing_ok=True)
    _owner_folder_outside(directory).unlink(missing_ok=True)


def drop_owner_record_of_a_vanished_dir(
    entry: Path, *, prefix: str = "", name_length: int | None = None
) -> None:
    name = entry.name
    suffixes = (_OWNER_STAMP, _OWNER_START, _OWNER_NAMESPACE, _OWNER_FOLDER)
    suffix = next((end for end in suffixes if name.endswith(end)), None)
    if suffix is None or not name.startswith(f".{prefix}"):
        return
    owned = entry.with_name(name[1 : -len(suffix)])
    if name_length in (None, len(owned.name)) and not DEFAULT_FILE_BACKEND.exists(owned):
        entry.unlink(missing_ok=True)
