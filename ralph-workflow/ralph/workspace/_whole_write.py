from __future__ import annotations

import errno
import os
import shutil
import sys
from contextlib import suppress
from pathlib import Path
from stat import S_IMODE, S_ISREG
from typing import TYPE_CHECKING, Final
from uuid import uuid4

from ralph.mcp.artifacts.idempotent_write import (
    atomic_write_text_if_changed,
    write_bytes_if_changed,
    write_text_if_changed,
)
from ralph.phases._agent_internal_paths import WRITE_STAGING_NAME

if TYPE_CHECKING:
    from ralph.mcp.artifacts.file_backend import FileBackend

_LABEL_OF_EVERY_FILE: Final[str] = "security.selinux"
_SWAP_IS_NOT_POSSIBLE_HERE: Final[frozenset[int]] = frozenset(
    {
        errno.EACCES,
        errno.EPERM,
        errno.EROFS,
        errno.EBUSY,
        errno.EXDEV,
        errno.ENOTSUP,
        errno.EOPNOTSUPP,
        errno.ENOSYS,
    }
)
_UNCHANGED: Final[str] = "The file is unchanged."
_NOT_CREATED: Final[str] = "The file was not created."
_DAMAGED: Final[str] = (
    "The file is damaged: its old content could not be put back. Check it and write it again."
)
_UNKNOWN: Final[str] = "The file may be damaged. Check it before you go on."
_PARTLY_ADDED: Final[str] = "A part of the text may be at the end of the file. Check it."


def write_whole_text(backend: FileBackend, path: Path, content: str) -> None:
    target = Path(os.path.realpath(path))
    found = _stat_or_none(target)
    needed = len(content.encode("utf-8"))

    def make_folder() -> None:
        backend.mkdir(path.parent, parents=True, exist_ok=True)

    def look_like_the_old_file(staging: Path) -> None:
        if found is None:
            return
        _require_same_owner(staging, found)
        staging.chmod(S_IMODE(found.st_mode))

    if found is None or _can_be_swapped(target, found):
        try:
            atomic_write_text_if_changed(
                backend,
                target,
                content,
                tmp_path=target.with_name(WRITE_STAGING_NAME),
                prepare_write=make_folder,
                prepare_replace=look_like_the_old_file,
            )
        except OSError as exc:
            if found is None:
                raise _failure(exc, target, needed, _NOT_CREATED) from exc
            if exc.errno not in _SWAP_IS_NOT_POSSIBLE_HERE:
                raise _failure(exc, target, needed, _UNCHANGED) from exc
        else:
            return
    _write_in_place(backend, target, content, needed)


def _write_in_place(backend: FileBackend, target: Path, content: str, needed: int) -> None:
    old = _bytes_or_none(backend, target)

    def check_space() -> None:
        if _free_bytes(target) < needed:
            full = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            raise _failure(full, target, needed, _UNCHANGED)

    try:
        write_text_if_changed(backend, target, content, prepare_write=check_space)
    except OSError as exc:
        if _UNCHANGED in str(exc):
            raise
        if old is None:
            raise _failure(exc, target, needed, _UNKNOWN) from exc
        if _bytes_or_none(backend, target) == old or _is_put_back(backend, target, old):
            raise _failure(exc, target, needed, _UNCHANGED) from exc
        raise _failure(exc, target, needed, _DAMAGED) from exc


def _is_put_back(backend: FileBackend, target: Path, old: bytes) -> bool:
    try:
        write_bytes_if_changed(backend, target, old)
    except OSError:
        return False
    return _bytes_or_none(backend, target) == old


def append_whole_text(path: Path, content: str) -> None:
    rest = memoryview(content.encode("utf-8"))
    needed = len(rest)
    is_new = not path.exists()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        opened = path.open("ab", buffering=0)
    except OSError as exc:
        outcome = _NOT_CREATED if is_new else _UNCHANGED
        raise _failure(exc, path, needed, outcome) from exc
    with opened as stream:
        descriptor = stream.fileno()
        before = os.fstat(descriptor).st_size
        try:
            while rest:
                rest = rest[os.write(descriptor, rest) :]
        except OSError as exc:
            outcome = _PARTLY_ADDED
            if os.fstat(descriptor).st_size == before + needed - len(rest):
                with suppress(OSError):
                    os.ftruncate(descriptor, before)
                    outcome = _UNCHANGED
                    if is_new:
                        path.unlink(missing_ok=True)
                        outcome = _NOT_CREATED
            raise _failure(exc, path, needed, outcome) from exc


def copy_whole_file(
    backend: FileBackend, source: Path, path: Path, *, staging_name: str = ""
) -> None:
    target = Path(os.path.realpath(path / source.name if path.is_dir() else path))
    found = _stat_or_none(target)
    wanted = source.stat()
    if found is not None and os.path.samestat(wanted, found):
        raise shutil.SameFileError(f"{source} and {path} are the same file")
    needed = wanted.st_size
    if found is None or _can_be_swapped(target, found):
        staging = target.with_name(staging_name or f"{WRITE_STAGING_NAME}.{uuid4().hex}")
        try:
            backend.mkdir(target.parent, parents=True, exist_ok=True)
            shutil.copy2(source, staging)
            if found is not None:
                _require_same_owner(staging, found)
            backend.replace(staging, target)
        except BaseException as exc:
            with suppress(OSError):
                backend.unlink(staging, missing_ok=True)
            if not isinstance(exc, OSError) or exc.errno is None:
                raise
            if found is None:
                raise _failure(exc, target, needed, _NOT_CREATED) from exc
            if exc.errno not in _SWAP_IS_NOT_POSSIBLE_HERE:
                raise _failure(exc, target, needed, _UNCHANGED) from exc
        else:
            return
    _copy_in_place(backend, source, target, needed)


def _copy_in_place(backend: FileBackend, source: Path, target: Path, needed: int) -> None:
    if _free_bytes(target) < needed:
        full = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        raise _failure(full, target, needed, _UNCHANGED)
    old = _bytes_or_none(backend, target)
    try:
        shutil.copy2(source, target)
    except OSError as exc:
        if old is None:
            raise _failure(exc, target, needed, _UNKNOWN) from exc
        outcome = _UNCHANGED if _is_put_back(backend, target, old) else _DAMAGED
        raise _failure(exc, target, needed, outcome) from exc


def _require_same_owner(staging: Path, found: os.stat_result) -> None:
    made = staging.stat()
    if (made.st_uid, made.st_gid) != (found.st_uid, found.st_gid):
        raise PermissionError(errno.EPERM, "the new file would have another owner")


def _stat_or_none(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _bytes_or_none(backend: FileBackend, path: Path) -> bytes | None:
    try:
        return backend.read_bytes(path)
    except OSError:
        return None


def _can_be_swapped(target: Path, found: os.stat_result) -> bool:
    return (
        S_ISREG(found.st_mode)
        and found.st_nlink == 1
        and os.access(target, os.W_OK)
        and not _has_extra_attributes(target)
    )


def _has_extra_attributes(target: Path) -> bool:
    if sys.platform == "linux":
        with suppress(OSError):
            return any(name != _LABEL_OF_EVERY_FILE for name in os.listxattr(target))
    return False


def _free_bytes(target: Path) -> int:
    folder = next(parent for parent in target.parents if parent.exists())
    return shutil.disk_usage(folder).free


def _failure(exc: OSError, target: Path, needed: int, outcome: str) -> OSError:
    if exc.errno == errno.ENOSPC:
        cause = (
            f"There is not enough disk space. {_free_bytes(target):,} bytes are free "
            f"and the file needs {needed:,} bytes."
        )
    elif exc.errno == errno.EDQUOT:
        cause = f"The disk quota is used up and the file needs {needed:,} bytes."
    else:
        cause = f"{exc.strerror or exc}."
    return OSError(exc.errno, f"{cause} {outcome}")


__all__ = ["append_whole_text", "copy_whole_file", "write_whole_text"]
