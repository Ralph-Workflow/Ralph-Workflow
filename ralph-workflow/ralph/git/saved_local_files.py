from __future__ import annotations

import hashlib
import os
import shlex
import stat
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Final
from uuid import uuid4

from loguru import logger

from ralph.git._said_once import stop_saying, warn_once
from ralph.git.merge_obstructions import listed_paths
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.process.manager import SubprocessError
from ralph.workspace._whole_write import copy_whole_file
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

__all__ = ["SAVE_FAILURES", "SavedFiles", "name_saved_files", "save_files"]

SAVE_FAILURES: Final = (SubprocessError, OSError, RuntimeError, ValueError)
_STORE: Final = "ralph-saved-files"
_KEPT_FOR: Final = timedelta(days=90)
_PRIVATE: Final = 0o700
_KEY_LENGTH: Final = 16
_DROPPED: Final = ".dropped"
_ASIDE: Final = ".ralph-aside-"
_LEFT_BEHIND_AFTER_SECONDS: Final = 60 * 60
_STAYS: Final = "a local file stays where it is"
_SHOWN_FILES: Final = 5


@dataclass(frozen=True, slots=True)
class _SavedCopy:
    path: str
    copy: Path
    folder: Path
    saved_at_ns: int
    is_new: bool = True


@dataclass(frozen=True, slots=True)
class SavedFiles:
    root: Path
    copies: tuple[_SavedCopy, ...] = ()
    saved_before: tuple[_SavedCopy, ...] = ()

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

    @contextmanager
    def taken_away(self) -> Iterator[None]:
        every = (*self.copies, *self.saved_before)
        stayed: set[str] = set()
        try:
            for saved in every:
                if not _took_away(self.root / saved.path, saved):
                    stayed.add(saved.path)
            yield
        finally:
            taken = [saved for saved in every if saved.path not in stayed]
            vacant = [saved for saved in taken if _is_vacant(self.root, saved.path)]
            needed = [saved for saved in vacant if not _was_put_back(self.root, saved)]
            replaced = [
                saved for saved in taken if saved not in vacant and _is_replaced(self.root, saved)
            ]
            needed += replaced
            SavedFiles(self.root, tuple(set(self.copies).difference(needed))).drop()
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


def _save(root: Path, store: Path, path: str) -> _SavedCopy:
    source = root / path
    folder = store / _key(source, path)
    target = folder / path
    if target.is_symlink() or target.exists():
        now = time.time_ns()
        os.utime(folder, ns=(now, now))
        return _SavedCopy(path, target, folder, now, is_new=False)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _copy(source, target)
    except SAVE_FAILURES:
        _remove(store, [folder])
        raise
    return _SavedCopy(path, target, folder, folder.stat().st_mtime_ns)


def _copy(source: Path, target: Path) -> None:
    if source.is_symlink():
        target.symlink_to(source.readlink())
    else:
        copy_whole_file(DEFAULT_FILE_BACKEND, source, target)


def _is_the_saved_version(file: Path, saved: _SavedCopy) -> bool:
    return _key(file, saved.path) == saved.folder.name


def _aside(place: Path, saved: _SavedCopy) -> Path:
    return place.with_name(f"{_ASIDE}{saved.folder.name}-{uuid4().hex}")


def _took_away(place: Path, saved: _SavedCopy) -> bool:
    aside = _aside(place, saved)
    try:
        if not _is_the_saved_version(saved.copy, saved):
            raise RuntimeError(f"its copy in {saved.folder} is not complete")
        place.rename(aside)
        with suppress(OSError):
            if _is_the_saved_version(aside, saved):
                aside.unlink()
                stop_saying(_STAYS, place)
                return True
        _move_to_vacant_place(aside, place)
        raise RuntimeError("it changed while it was being saved")
    except SAVE_FAILURES as exc:
        earlier = f". An earlier version is in {aside}" if _is_there(aside) else ""
        warn_once(
            _STAYS,
            place,
            f"{place} stays where it is, and incoming commits with a file at the same place wait: "
            f"{exc}{earlier}",
        )
        return False


def _is_there(place: Path) -> bool:
    try:
        place.lstat()
    except OSError:
        return False
    return True


def _move_to_vacant_place(file: Path, place: Path) -> None:
    try:
        os.link(file, place, follow_symlinks=False)
    except OSError:
        if _is_there(place):
            raise
        file.rename(place)
    else:
        file.unlink()


def _is_vacant(root: Path, path: str) -> bool:
    above = [root / parent for parent in list(Path(path).parents)[:-1]]
    return not _is_there(root / path) and not any(
        folder.is_symlink() or (folder.exists() and not folder.is_dir()) for folder in above
    )


def _was_put_back(root: Path, saved: _SavedCopy) -> bool:
    place = root / saved.path
    aside = _aside(place, saved)
    try:
        place.parent.mkdir(parents=True, exist_ok=True)
        _copy(saved.copy, aside)
        if not _is_the_saved_version(aside, saved):
            raise RuntimeError("the new copy is not complete")
        _move_to_vacant_place(aside, place)
    except SAVE_FAILURES as exc:
        with suppress(OSError):
            aside.unlink(missing_ok=True)
        logger.error(
            "{} could not be put back after an update that did not happen: {}. It is saved until "
            "{}; get it in a new folder with `{}`",
            place,
            exc,
            _deleted_on(datetime.now(UTC).timestamp()),
            _into_a_new_folder(saved),
        )
        return False
    return True


def _drop(saved: _SavedCopy) -> None:
    aside = saved.folder.with_name(f"{saved.folder.name}{_DROPPED}")
    saved.folder.rename(aside)
    if aside.stat().st_mtime_ns != saved.saved_at_ns:
        aside.rename(saved.folder)
        return
    _remove(aside.parent, [aside])


def _is_replaced(root: Path, saved: _SavedCopy) -> bool:
    try:
        return not _is_the_saved_version(root / saved.path, saved)
    except OSError:
        return True


def _deleted_on(saved_at: float) -> str:
    return (datetime.fromtimestamp(saved_at, UTC) + _KEPT_FOR).date().isoformat()


def _into_a_new_folder(saved: _SavedCopy) -> str:
    folder = f"~/{shlex.quote(f'{Path(saved.path).name}.{saved.folder.name}.saved')}"
    return f"mkdir -m 700 {folder} && cp -pP {shlex.quote(str(saved.copy))} {folder}/"


def _way_back(root: Path, saved: _SavedCopy) -> str:
    compare = shlex.join(("diff", str(saved.copy), str(root / saved.path)))
    return (
        f"\n- {saved.path}: compare with `{compare}`, get yours in a new folder with "
        f"`{_into_a_new_folder(saved)}`"
    )


def _tell(root: Path, saved: Sequence[_SavedCopy]) -> None:
    lines = [_way_back(root, entry) for entry in saved[:_SHOWN_FILES]]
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
    saved_before: list[_SavedCopy] = []
    for path in paths:
        try:
            copy = _save(root, store, path)
        except SAVE_FAILURES as exc:
            SavedFiles(root, tuple(saved)).drop()
            why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            raise RuntimeError(f"{path}: {why}") from exc
        (saved if copy.is_new else saved_before).append(copy)
    return SavedFiles(root, tuple(saved), tuple(saved_before))


def _remove(store: Path, folders: Iterable[Path]) -> None:
    for folder in folders:
        with suppress(FileNotFoundError):
            FsWorkspace(store).delete(folder.name, recursive=True)


def _files_in(folder: Path) -> list[str]:
    return [
        str(place.relative_to(folder))
        for place in DEFAULT_FILE_BACKEND.glob(folder, "**/*")
        if place.is_symlink() or place.is_file()
    ]


def _some_names(names: Sequence[str]) -> str:
    more = len(names) - _SHOWN_FILES
    shown = ", ".join(names[:_SHOWN_FILES])
    return f"{shown} and {more} more" if more > 0 else shown


def _clear_up_after_a_kill(root: Path, store: Path) -> None:
    for folder in DEFAULT_FILE_BACKEND.glob(store, "*"):
        for path in _files_in(folder):
            saved = _SavedCopy(path, folder / path, folder, 0)
            beside = DEFAULT_FILE_BACKEND.glob((root / path).parent, f"{_ASIDE}{folder.name}-*")
            for aside in list(beside):
                _put_right(root / path, aside, saved)


def _put_right(place: Path, aside: Path, saved: _SavedCopy) -> None:
    try:
        if time.time() - aside.lstat().st_ctime < _LEFT_BEHIND_AFTER_SECONDS:
            return
        complete = _is_the_saved_version(aside, saved)
        if complete and not _is_there(place):
            _move_to_vacant_place(aside, place)
            return
        if complete and _is_the_saved_version(saved.copy, saved):
            aside.unlink()
            return
        reason = f"it differs from the copy in {saved.folder}"
    except SAVE_FAILURES as exc:
        reason = str(exc)
    logger.warning(
        "{} was left behind when Ralph Workflow was killed while it moved {}. It stays, because {}. "
        "Delete it when you do not need it",
        aside,
        place,
        reason,
    )


def name_saved_files(root: Path) -> None:
    ends_before = (datetime.now(UTC) - _KEPT_FOR).timestamp()
    try:
        store = _store_of(root)
        _clear_up_after_a_kill(root, store)
        ages = {folder: folder.stat().st_mtime for folder in DEFAULT_FILE_BACKEND.glob(store, "*")}
        _remove(store, [folder for folder, saved_at in ages.items() if saved_at < ends_before])
    except SAVE_FAILURES as exc:
        logger.warning("saved local files of {} could not be checked: {}", root, exc)
        return
    remaining = {folder: at for folder, at in ages.items() if at >= ends_before}
    if remaining:
        logger.warning(
            "{} saved local file(s) that updates had replaced are in {}; the next one is deleted "
            "on {}: {}",
            len(remaining),
            store,
            _deleted_on(min(remaining.values())),
            _some_names(sorted({name for folder in remaining for name in _files_in(folder)})),
        )
