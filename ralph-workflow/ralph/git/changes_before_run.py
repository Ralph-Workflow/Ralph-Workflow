from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple

from git import Repo
from git.exc import GitError
from loguru import logger

from ralph.checked_accessors import as_mapping, as_str
from ralph.git._dirty_paths import snapshot_dirty_paths_strict
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_bytes_if_changed

if TYPE_CHECKING:
    from collections.abc import Collection

_RECORD_NAME: Final = "ralph-run-start-changes"
_CONTENT: Final = "sha256:"
_MAX_CONTENT_BYTES: Final = 8 * 1024 * 1024
_MAX_CONTENT_FILES: Final = 500
_MAX_CONTENT_BYTES_IN_ALL: Final = 64 * 1024 * 1024


class UncommittedChanges(NamedTuple):
    of_this_run: tuple[str, ...]
    from_before: tuple[str, ...]


def _changed_paths(root: Path) -> tuple[str, ...]:
    paths = snapshot_dirty_paths_strict(root)
    if paths is None:
        raise OSError(f"the changes in {root} could not be listed")
    return tuple(
        sorted(
            path
            for path in paths
            if not path.startswith(".agent/")
            and not (path.endswith("/") and (root / path / ".git").exists())
        )
    )


def _mark(root: Path, path: str, *, by_content: bool) -> str:
    target = root / path
    try:
        found = target.lstat()
        if stat.S_ISLNK(found.st_mode):
            return f"link:{target.readlink()}"
        if not stat.S_ISREG(found.st_mode):
            return "not a file"
        if by_content and found.st_size <= _MAX_CONTENT_BYTES:
            digest = hashlib.sha256(DEFAULT_FILE_BACKEND.read_bytes(target)).hexdigest()
            return f"{_CONTENT}{digest}:{found.st_mode:o}"
    except OSError:
        return "gone"
    return f"{found.st_ino}:{found.st_size}:{found.st_mtime_ns}:{found.st_mode:o}"


def _size(target: Path) -> int:
    try:
        found = target.lstat()
    except OSError:
        return 0
    return found.st_size if found.st_size <= _MAX_CONTENT_BYTES else 0


def _marks(root: Path, paths: Collection[str]) -> dict[str, str]:
    by_content = (
        len(paths) <= _MAX_CONTENT_FILES
        and sum(_size(root / path) for path in paths) <= _MAX_CONTENT_BYTES_IN_ALL
    )
    return {path: _mark(root, path, by_content=by_content) for path in paths}


def _record_path(root: Path) -> Path:
    with Repo(root) as repo:
        return Path(repo.git_dir) / _RECORD_NAME


def _store(target: Path, marks: dict[str, str]) -> None:
    atomic_write_bytes_if_changed(
        DEFAULT_FILE_BACKEND,
        target,
        json.dumps(marks).encode(),
        tmp_path=target.with_suffix(f".{os.getpid()}.tmp"),
    )


def remember_changes_before_run(root: Path) -> None:
    if not (root / ".git").exists():
        return
    try:
        target = _record_path(root)
        DEFAULT_FILE_BACKEND.unlink(target, missing_ok=True)
        _store(target, _marks(root, _changed_paths(root)))
    except (GitError, OSError, RuntimeError, ValueError) as exc:
        logger.warning("Could not note which changes were here before the run: {}", exc)


def _remembered(root: Path) -> dict[str, str]:
    try:
        raw = DEFAULT_FILE_BACKEND.read_bytes(_record_path(root))
    except FileNotFoundError:
        return {}
    payload: object = json.loads(raw)
    fields = as_mapping(payload, field="changes before the run")
    return {path: as_str(mark, field=path) for path, mark in fields.items()}


def _is_unchanged(root: Path, path: str, mark: str) -> bool:
    return mark == _mark(root, path, by_content=mark.startswith(_CONTENT))


def forget_committed_changes(root: Path) -> tuple[str, ...]:
    before = _remembered(root)
    still_open = frozenset(_changed_paths(root))
    committed = {path: mark for path, mark in before.items() if path not in still_open}
    if committed:
        _store(
            _record_path(root), {path: mark for path, mark in before.items() if path in still_open}
        )
    return tuple(
        sorted(path for path, mark in committed.items() if _is_unchanged(root, path, mark))
    )


def uncommitted_changes(root: Path) -> UncommittedChanges:
    before = _remembered(root)
    of_this_run: list[str] = []
    from_before: list[str] = []
    for path in _changed_paths(root):
        mark = before.get(path)
        unchanged = mark is not None and _is_unchanged(root, path, mark)
        (from_before if unchanged else of_this_run).append(path)
    return UncommittedChanges(tuple(of_this_run), tuple(from_before))


__all__ = [
    "UncommittedChanges",
    "forget_committed_changes",
    "remember_changes_before_run",
    "uncommitted_changes",
]
