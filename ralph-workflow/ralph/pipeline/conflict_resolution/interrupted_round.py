from __future__ import annotations

import gzip
import json
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.errors import GitOperationError
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.kept_versions import keep_versions, remove_kept_version
from ralph.git.operations import _resolve_gitdir_paths, get_head_sha
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_bytes_if_changed
from ralph.pipeline.conflict_resolution.state_before_agent import (
    StateBeforeAgent,
    put_back_unrequested,
    versions_to_keep,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping
    from pathlib import Path

__all__ = ["LARGEST_RECORD", "forget_round", "remember_round", "settle_interrupted_round"]

_FILE: Final = "ralph-before-agent.json.gz"
_KEPT_AS: Final = "before-agent"
LARGEST_RECORD: Final = 64 * 1024 * 1024
_HEAD: Final = "head"
_NUMBERS: Final = ("rebase-merge/msgnum", "rebase-apply/next")
_ONTO: Final = ("rebase-merge/onto", "rebase-apply/onto")
_TIP: Final = ("rebase-merge/orig-head", "rebase-apply/orig-head")
_FAILURES: Final[tuple[type[Exception], ...]] = (
    *GIT_CALL_FAILURES,
    GitOperationError,
    EOFError,
    KeyError,
    TypeError,
    zlib.error,
)


@dataclass(frozen=True)
class _Round:
    position: dict[str, str]
    kept: str
    scope: frozenset[str]
    before: StateBeforeAgent


def remember_round(root: Path, before: StateBeforeAgent, scope: Collection[str]) -> None:
    folder = _git_folder(root)
    if folder is None:
        return
    try:
        rows = _as_rows(before, scope)
        kept = keep_versions(
            root, _KEPT_AS, versions_to_keep(root, before), message=f"before the round in {folder}"
        )
        record: dict[str, object] = {"position": _position(root, folder), "kept": kept, **rows}
        text = json.dumps(record).encode()
        if len(text) > LARGEST_RECORD:
            remove_kept_version(root, kept)
            raise RuntimeError(f"it would be larger than {LARGEST_RECORD} bytes")
        atomic_write_bytes_if_changed(
            DEFAULT_FILE_BACKEND,
            folder / _FILE,
            gzip.compress(text, compresslevel=1),
            tmp_path=folder / f"{_FILE}.tmp",
        )
    except _FAILURES as exc:
        logger.warning(
            "conflict_resolution: the state before this round could not be saved, so a round that "
            "gets interrupted cannot be cleaned up: {}",
            exc,
        )


def forget_round(root: Path) -> None:
    folder = _git_folder(root)
    if folder is None or not (folder / _FILE).exists():
        return
    try:
        kept = _read(folder / _FILE).kept
    except _FAILURES:
        kept = ""
    try:
        (folder / _FILE).unlink(missing_ok=True)
        if kept:
            remove_kept_version(root, kept)
    except _FAILURES as exc:
        logger.warning("conflict_resolution: {} could not be removed: {}", folder / _FILE, exc)


def settle_interrupted_round(root: Path) -> str:
    folder = _git_folder(root)
    if folder is None or not (folder / _FILE).exists():
        return ""
    try:
        now = _position(root, folder)
        reason = _put_back(root, _read(folder / _FILE), now) if now["operation"] else ""
    except _FAILURES as exc:
        reason = (
            "a conflict round was interrupted, and the state before it cannot be read, so nothing "
            f"was put back: {exc}"
        )
    if reason:
        return (
            f"{reason}. If the folder is as you want it, delete {folder / _FILE}; the run then "
            "goes on"
        )
    forget_round(root)
    return ""


def _put_back(root: Path, saved: _Round, now: dict[str, str]) -> str:
    if any(saved.position.get(name) != now[name] for name in now if name != _HEAD):
        return ""
    if saved.position[_HEAD] != now[_HEAD]:
        return (
            f"a conflict round was interrupted, and HEAD moved from {saved.position[_HEAD]} to "
            f"{now[_HEAD]} since it began, so nothing was put back"
        )
    put_back = put_back_unrequested(root, saved.before, saved.scope)
    if put_back is not None and not put_back[2]:
        return ""
    paths = "" if put_back is None else f": {', '.join(put_back[2])}"
    return f"a conflict round left changes outside the conflict that could not be put back{paths}"


def _git_folder(root: Path) -> Path | None:
    try:
        return _resolve_gitdir_paths(root)[0]
    except (OSError, ValueError):
        return None


def _position(root: Path, folder: Path) -> dict[str, str]:
    rebasing = (folder / "rebase-merge").exists() or (folder / "rebase-apply").exists()
    merged = _first(folder, ("MERGE_HEAD",))
    return {
        "operation": "rebase" if rebasing else "merge" if merged else "",
        "replayed": _first(folder, ("REBASE_HEAD",)) if rebasing else merged,
        "number": _first(folder, _NUMBERS),
        "onto": _first(folder, _ONTO),
        "branch tip": _first(folder, _TIP),
        "began": _written_at(folder, (*_ONTO, "MERGE_HEAD")),
        _HEAD: get_head_sha(root),
    }


def _first(folder: Path, names: Iterable[str]) -> str:
    for name in names:
        if (folder / name).is_file():
            return (folder / name).read_text(encoding="utf-8").strip()
    return ""


def _written_at(folder: Path, names: Iterable[str]) -> str:
    written = ((folder / name).stat().st_mtime_ns for name in names if (folder / name).is_file())
    return str(next(written, ""))


def _as_rows(before: StateBeforeAgent, scope: Collection[str]) -> dict[str, list[list[str]]]:
    return {
        "scope": [[path] for path in scope],
        "index": [[path, *entries] for path, entries in before.index.items()],
        "edited": [[path, *file] for path, file in before.edited.items()],
        "untracked": [[path, str(size), str(time)] for path, size, time in before.untracked],
        "ignored": [[path] for path in before.ignored],
        "permissions": [[path, str(mode)] for path, mode in before.permissions.items()],
    }


def _read(file: Path) -> _Round:
    with file.open("rb") as packed, gzip.GzipFile(fileobj=packed) as content:
        text = content.read(LARGEST_RECORD + 1)
    if len(text) > LARGEST_RECORD:
        raise ValueError(f"{file} is too large")
    saved: object = json.loads(text)
    if not isinstance(saved, dict):
        raise TypeError(f"{file} holds no record")
    position: object = saved["position"]
    if not isinstance(position, dict):
        raise TypeError(f"{file} does not say which round it belongs to")
    return _Round(
        position={str(name): str(value) for name, value in position.items()},
        kept=str(saved["kept"]),
        scope=frozenset(path for (path,) in _rows(saved, "scope")),
        before=StateBeforeAgent(
            index={path: tuple(entries) for path, *entries in _rows(saved, "index")},
            edited={path: (mode, blob) for path, mode, blob in _rows(saved, "edited")},
            untracked=frozenset(
                (path, int(size), int(time)) for path, size, time in _rows(saved, "untracked")
            ),
            ignored=frozenset(path for (path,) in _rows(saved, "ignored")),
            permissions={path: int(mode) for path, mode in _rows(saved, "permissions")},
        ),
    )


def _rows(saved: Mapping[object, object], name: str) -> list[list[str]]:
    return [[str(field) for field in _list(row, name)] for row in _list(saved[name], name)]


def _list(value: object, name: str) -> list[object]:
    if not isinstance(value, list):
        raise TypeError(f"{name} is not a list")
    return [*value]
