from __future__ import annotations

import hashlib
import os
import shlex
import stat
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.merge_obstructions import listed_paths
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.process.manager import SubprocessError
from ralph.workspace._whole_write import copy_whole_file
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

__all__ = ["SAVE_FAILURES", "SavedFiles", "name_saved_files", "save_files"]

SAVE_FAILURES: Final = (SubprocessError, OSError, RuntimeError, ValueError)
_STORE: Final = "ralph-saved-files"
_KEPT_FOR: Final = timedelta(days=90)
_PRIVATE: Final = 0o700
_KEY_LENGTH: Final = 16
_DROPPED: Final = ".dropped"
_SHOWN_FILES: Final = 5


@dataclass(frozen=True, slots=True)
class _SavedCopy:
    path: str
    copy: Path
    folder: Path
    saved_at_ns: int


@dataclass(frozen=True, slots=True)
class SavedFiles:
    root: Path
    copies: tuple[_SavedCopy, ...] = ()

    def announce(self) -> None:
        if self.copies:
            _tell(self.root, self.copies)

    def drop(self) -> None:
        for saved in self.copies:
            with suppress(*SAVE_FAILURES):
                _drop(saved)

    def drop_unless_replaced(self) -> None:
        replaced = [saved for saved in self.copies if _is_replaced(self.root, saved)]
        SavedFiles(self.root, tuple(set(self.copies).difference(replaced))).drop()
        SavedFiles(self.root, tuple(replaced)).announce()


def _store_of(root: Path) -> Path:
    asked = listed_paths(root, "store", "rev-parse", "--git-common-dir")
    return (root / "".join(asked).removesuffix("\n")).resolve() / _STORE


def _key(source: Path, path: str) -> str:
    mode = source.lstat().st_mode
    digest = hashlib.sha256(f"{path}\0{mode:o}\0".encode(errors="surrogateescape"))
    if stat.S_ISLNK(mode):
        digest.update(os.fsencode(source.readlink()))
    else:
        with source.open("rb") as content:
            digest.update(hashlib.file_digest(content, "sha256").digest())
    return digest.hexdigest()[:_KEY_LENGTH]


def _save(root: Path, store: Path, path: str) -> _SavedCopy | None:
    source = root / path
    folder = store / _key(source, path)
    target = folder / path
    if target.is_symlink() or target.exists():
        now = time.time_ns()
        os.utime(folder, ns=(now, now))
        return None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            target.symlink_to(source.readlink())
        else:
            copy_whole_file(DEFAULT_FILE_BACKEND, source, target)
    except SAVE_FAILURES:
        _remove(store, [folder])
        raise
    return _SavedCopy(path, target, folder, folder.stat().st_mtime_ns)


def _drop(saved: _SavedCopy) -> None:
    aside = saved.folder.with_name(f"{saved.folder.name}{_DROPPED}")
    saved.folder.rename(aside)
    if aside.stat().st_mtime_ns != saved.saved_at_ns:
        aside.rename(saved.folder)
        return
    _remove(aside.parent, [aside])


def _is_replaced(root: Path, saved: _SavedCopy) -> bool:
    try:
        return _key(root / saved.path, saved.path) != saved.folder.name
    except OSError:
        return True


def _deleted_on(saved_at: float) -> str:
    return (datetime.fromtimestamp(saved_at, UTC) + _KEPT_FOR).date().isoformat()


def _tell(root: Path, saved: Sequence[_SavedCopy]) -> None:
    lines = [
        f"\n- {entry.path}: compare with "
        f"`{shlex.join(('diff', str(entry.copy), str(root / entry.path)))}`, take yours back with "
        f"`{shlex.join(('cp', '-pP', str(entry.copy), str(root / entry.path)))}`"
        for entry in saved[:_SHOWN_FILES]
    ]
    more = len(saved) - _SHOWN_FILES
    logger.warning(
        "{} local file(s) in {} that git does not track are replaced, because incoming commits "
        "have files at the same place. Your versions are saved until {}. Git tracks these files "
        "from now on, so do not commit private content in them.{}{}",
        len(saved),
        root,
        _deleted_on(datetime.now(UTC).timestamp()),
        "".join(lines),
        f"\n- and {more} more in {saved[0].folder.parent}" if more > 0 else "",
    )


def save_files(root: Path, paths: Sequence[str]) -> SavedFiles:
    if not paths:
        return SavedFiles(root)
    store = _store_of(root)
    store.mkdir(mode=_PRIVATE, exist_ok=True)
    saved: list[_SavedCopy] = []
    for path in paths:
        try:
            copy = _save(root, store, path)
        except SAVE_FAILURES as exc:
            SavedFiles(root, tuple(saved)).drop()
            why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            raise RuntimeError(f"{path}: {why}") from exc
        if copy is not None:
            saved.append(copy)
    return SavedFiles(root, tuple(saved))


def _remove(store: Path, folders: Iterable[Path]) -> None:
    for folder in folders:
        with suppress(FileNotFoundError):
            FsWorkspace(store).delete(folder.name, recursive=True)


def name_saved_files(root: Path) -> None:
    ends_before = (datetime.now(UTC) - _KEPT_FOR).timestamp()
    try:
        store = _store_of(root)
        ages = {folder: folder.stat().st_mtime for folder in DEFAULT_FILE_BACKEND.glob(store, "*")}
        _remove(store, [folder for folder, saved_at in ages.items() if saved_at < ends_before])
    except SAVE_FAILURES as exc:
        logger.warning("saved local files of {} could not be checked: {}", root, exc)
        return
    remaining = [saved_at for saved_at in ages.values() if saved_at >= ends_before]
    if remaining:
        logger.warning(
            "{} saved local file(s) that updates had replaced are in {}; the next one is deleted "
            "on {}",
            len(remaining),
            store,
            _deleted_on(min(remaining)),
        )
