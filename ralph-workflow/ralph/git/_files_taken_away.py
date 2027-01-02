from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final, cast

from loguru import logger

from ralph.git._lock_paths import find_git_dirs
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.workspace._whole_write import write_whole_text

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

__all__ = [
    "SAVED_FILES",
    "files_taken_away",
    "forget_taken_away",
    "note_taken_away",
    "on_one_disk",
    "own_git_folder",
    "shared_git_folder",
]

SAVED_FILES: Final = "ralph-saved-files"
_NOTE: Final = "ralph-files-taken-away.json"


def _git_folders(root: Path) -> tuple[Path, Path]:
    git_dirs = find_git_dirs(root)
    if git_dirs is None:
        raise RuntimeError(f"the git folder of {root} could not be found")
    own, shared = git_dirs
    if shared is None and DEFAULT_FILE_BACKEND.exists(own / "commondir"):
        raise RuntimeError(f"{own / 'commondir'} could not be read")
    return own, shared or own


def shared_git_folder(root: Path) -> Path:
    return _git_folders(root)[1].resolve()


def own_git_folder(root: Path) -> Path:
    return _git_folders(root)[0]


def on_one_disk(one: Path, other: Path) -> bool:
    return one.stat().st_dev == other.stat().st_dev


def files_taken_away(root: Path) -> dict[str, str]:
    note = own_git_folder(root) / _NOTE
    try:
        content = b"" if note.is_symlink() else DEFAULT_FILE_BACKEND.read_bytes(note)
    except FileNotFoundError:
        return {}
    try:
        noted = cast("object", json.loads(content))
    except ValueError:
        noted = None
    if isinstance(noted, dict):
        return {str(path): str(key) for path, key in cast("dict[object, object]", noted).items()}
    damaged = note.with_suffix(".damaged")
    DEFAULT_FILE_BACKEND.replace(note, damaged)
    logger.warning(
        "{} does not say any more which local files Ralph Workflow moved away from {}, so none of "
        "them is put back. It is kept as {}. Look in {} for files that are missing",
        note,
        root,
        damaged,
        shared_git_folder(root) / SAVED_FILES,
    )
    return {}


def note_taken_away(root: Path, keys: Mapping[str, str]) -> None:
    _write(root, {**files_taken_away(root), **keys})


def forget_taken_away(root: Path, paths: Iterable[str]) -> None:
    done = set(paths)
    _write(root, {path: key for path, key in files_taken_away(root).items() if path not in done})


def _write(root: Path, noted: Mapping[str, str]) -> None:
    write_whole_text(DEFAULT_FILE_BACKEND, own_git_folder(root) / _NOTE, json.dumps(noted))
