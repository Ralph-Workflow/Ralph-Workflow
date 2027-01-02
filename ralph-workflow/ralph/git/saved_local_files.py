from __future__ import annotations

import hashlib
import os
import re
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

from ralph.git._files_taken_away import (
    SAVED_FILES,
    files_taken_away,
    forget_taken_away,
    note_taken_away,
    on_one_disk,
    own_git_folder,
    shared_git_folder,
)
from ralph.git._said_once import stop_saying, warn_once
from ralph.git.git_file_list import without_entries_behind_links
from ralph.git.merge_obstructions import listed_paths
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.phases._agent_internal_paths import MOVED_AWAY_GLOB, WRITE_STAGING_NAME
from ralph.process.manager import SubprocessError
from ralph.workspace._whole_write import copy_whole_file
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

__all__ = [
    "SAVE_FAILURES",
    "SavedFiles",
    "name_saved_files",
    "put_back_files",
    "save_files",
    "take_in_leftovers",
]

SAVE_FAILURES: Final = (SubprocessError, OSError, RuntimeError, ValueError)
_KEPT_FOR: Final = timedelta(days=90)
_PRIVATE: Final = 0o700
_KEY_LENGTH: Final = 16
_DROPPED: Final = ".dropped"
_MOVED_AWAY: Final = "ralph-moved-away"
_IGNORES: Final = ".gitignore"
_STAYS: Final = "a local file stays where it is"
_LINK_ABOVE: Final = "a folder above it is a link now"
_SHOWN_FILES: Final = 5
_TRACKED: Final = re.compile(r"[0-7]{6} [0-9a-f]{40,64} [0-3]\t(?P<path>.+)", re.DOTALL)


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
    def taken_away(self) -> Iterator[frozenset[str]]:
        found = (*self.copies, *self.saved_before)
        every = _noted(self.root, found)
        stayed = {saved.path for saved in found if saved not in every}
        try:
            for saved in every:
                if not _took_away(self.root, saved):
                    stayed.add(saved.path)
            yield frozenset(stayed)
        finally:
            taken = [saved for saved in every if saved.path not in stayed]
            vacant = [saved for saved in taken if _is_vacant(self.root, saved.path)]
            needed = [saved for saved in vacant if not _was_put_back(self.root, saved)]
            _forget(self.root, {saved.path for saved in every if saved not in needed})
            replaced = [
                saved for saved in taken if saved not in vacant and _is_replaced(self.root, saved)
            ]
            needed += replaced
            SavedFiles(self.root, tuple(set(self.copies).difference(needed))).drop()
            SavedFiles(self.root, tuple(replaced)).announce()


def _store_of(root: Path) -> Path:
    return _no_link(shared_git_folder(root) / SAVED_FILES)


def _no_link(folder: Path) -> Path:
    if folder.is_symlink():
        raise RuntimeError(f"{folder} is a link, and Ralph Workflow saves no file behind a link")
    return folder


def _key(source: Path, path: str) -> str:
    mode = source.lstat().st_mode
    digest = hashlib.sha256(f"{path}\0{mode:o}\0".encode(errors="surrogateescape"))
    if stat.S_ISLNK(mode):
        digest.update(os.fsencode(source.readlink()))
    else:
        with source.open("rb") as content:
            digest.update(hashlib.file_digest(content, "sha256").digest())
    return digest.hexdigest()[:_KEY_LENGTH]


def _is_behind_a_link(root: Path, path: str) -> bool:
    return not [*without_entries_behind_links(root, (path,))]


def _place_in(root: Path, path: str) -> Path:
    if _is_behind_a_link(root, path):
        raise RuntimeError(_LINK_ABOVE)
    return root / path


def _save(root: Path, store: Path, path: str) -> _SavedCopy:
    source = _place_in(root, path)
    folder = store / _key(source, path)
    target = folder / path
    if target.is_symlink() or target.exists():
        now = time.time_ns()
        os.utime(folder, ns=(now, now), follow_symlinks=False)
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


def _noted(root: Path, every: tuple[_SavedCopy, ...]) -> tuple[_SavedCopy, ...]:
    if not every:
        return every
    try:
        note_taken_away(root, {saved.path: saved.folder.name for saved in every})
    except SAVE_FAILURES as exc:
        warn_once(
            _STAYS,
            root,
            f"local files in {root} stay where they are, and incoming commits with a file at the "
            f"same place wait: what is moved away could not be noted: {exc}",
        )
        return ()
    stop_saying(_STAYS, root)
    return every


def _forget(root: Path, paths: set[str]) -> None:
    if not paths:
        return
    try:
        forget_taken_away(root, paths)
    except SAVE_FAILURES as exc:
        logger.warning("the note on files moved away in {} could not be updated: {}", root, exc)


def _moved_away(root: Path) -> Path:
    git_folder = own_git_folder(root)
    if on_one_disk(root, git_folder):
        folder = _no_link(git_folder / _MOVED_AWAY)
        folder.mkdir(mode=_PRIVATE, exist_ok=True)
        return folder
    folder = _no_link(_no_link(root / ".agent") / _MOVED_AWAY)
    folder.parent.mkdir(exist_ok=True)
    folder.mkdir(mode=_PRIVATE, exist_ok=True)
    write_text_if_changed(DEFAULT_FILE_BACKEND, folder / _IGNORES, "*\n")
    return folder


def _aside(root: Path, saved: _SavedCopy) -> Path:
    return _moved_away(root) / f"{saved.folder.name}-{uuid4().hex}"


def _took_away(root: Path, saved: _SavedCopy) -> bool:
    place = root / saved.path
    aside: Path | None = None
    try:
        aside = _aside(root, saved)
        if not _is_the_saved_version(saved.copy, saved):
            raise RuntimeError(f"its copy in {saved.folder} is not complete")
        _place_in(root, saved.path).rename(aside)
        with suppress(OSError):
            if _is_the_saved_version(aside, saved):
                aside.unlink()
                stop_saying(_STAYS, place)
                return True
        _move_to_vacant_place(aside, _place_in(root, saved.path))
        raise RuntimeError("it changed while it was being saved")
    except SAVE_FAILURES as exc:
        earlier = (
            f". An earlier version is in {aside}" if aside is not None and _is_there(aside) else ""
        )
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
    return not (
        _is_behind_a_link(root, path)
        or _is_there(root / path)
        or any(folder.exists() and not folder.is_dir() for folder in above)
    )


def _was_put_back(root: Path, saved: _SavedCopy) -> bool:
    place = root / saved.path
    aside: Path | None = None
    try:
        aside = _aside(root, saved)
        place.parent.mkdir(parents=True, exist_ok=True)
        _copy(saved.copy, aside)
        if not _is_the_saved_version(aside, saved):
            raise RuntimeError("the new copy is not complete")
        _move_to_vacant_place(aside, _place_in(root, saved.path))
    except SAVE_FAILURES as exc:
        with suppress(OSError):
            if aside is not None:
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
        return not _is_the_saved_version(_place_in(root, saved.path), saved)
    except (OSError, RuntimeError):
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


def take_in_leftovers(root: Path) -> None:
    beside: dict[Path, list[_SavedCopy]] = {}
    try:
        for folder in DEFAULT_FILE_BACKEND.glob(_store_of(root), "*"):
            for path in without_entries_behind_links(root, _files_in(folder)):
                copy = _SavedCopy(path, folder / path, folder, 0)
                beside.setdefault((root / path).parent, []).append(copy)
    except SAVE_FAILURES as exc:
        logger.warning("files left behind in {} could not be looked for: {}", root, exc)
        return
    for parent, copies in beside.items():
        for leftover in list(DEFAULT_FILE_BACKEND.glob(parent, MOVED_AWAY_GLOB)):
            if not _is_behind_a_link(root, copies[0].path):
                _take_in(root, leftover, copies)


def _take_in(root: Path, leftover: Path, copies: Sequence[_SavedCopy]) -> None:
    try:
        same = [saved for saved in copies if _is_saved_as(leftover, saved)]
        if same:
            note_taken_away(root, {saved.path: saved.folder.name for saved in same})
            leftover.unlink()
        else:
            leftover.rename(_moved_away(root) / leftover.name)
    except SAVE_FAILURES as exc:
        logger.warning(
            "{} was left behind when Ralph Workflow was killed while it moved a local file, and it "
            "could not be taken out of the project: {}. Do not commit it",
            leftover,
            exc,
        )


def _clear_up_after_a_kill(root: Path, store: Path) -> None:
    for leftover in list(DEFAULT_FILE_BACKEND.glob(_moved_away(root), "*")):
        if leftover.name == _IGNORES:
            continue
        if leftover.name.startswith(WRITE_STAGING_NAME) or _has_a_copy(store, leftover):
            leftover.unlink()
            continue
        logger.warning(
            "{} was left behind when Ralph Workflow was killed while it moved a local file in {}. "
            "It stays, because it differs from every saved copy. Delete it when you do not need it",
            leftover,
            root,
        )


def _has_a_copy(store: Path, leftover: Path) -> bool:
    folder = store / leftover.name.partition("-")[0]
    copies = [_SavedCopy(path, folder / path, folder, 0) for path in _files_in(folder)]
    return any(_is_saved_as(leftover, saved) for saved in copies)


def _is_saved_as(leftover: Path, saved: _SavedCopy) -> bool:
    try:
        return _is_the_saved_version(leftover, saved) and _is_the_saved_version(saved.copy, saved)
    except OSError:
        return False


def put_back_files(root: Path) -> None:
    try:
        noted = files_taken_away(root)
        if not noted:
            return
        store = _store_of(root)
        tracked = _tracked_files(root)
    except SAVE_FAILURES as exc:
        logger.warning(
            "files that Ralph Workflow moved away in {} could not be checked: {}", root, exc
        )
        return
    copies = [_SavedCopy(path, store / key / path, store / key, 0) for path, key in noted.items()]
    _forget(
        root, {saved.path for saved in copies if _is_settled(root, saved, saved.path in tracked)}
    )


def _tracked_files(root: Path) -> set[str]:
    rows = [
        _TRACKED.fullmatch(row)
        for row in listed_paths(root, "tracked", "ls-files", "-z", "--stage")
    ]
    names = {row["path"] for row in rows if row is not None}
    if not rows or None in rows:
        raise RuntimeError("git did not say which files it tracks")
    return names


def _is_settled(root: Path, saved: _SavedCopy, is_tracked: bool) -> bool:
    place = root / saved.path
    if not _is_replaced(root, saved):
        return True
    if not _is_there(saved.copy):
        logger.warning(
            "{} was moved away for an update that was killed, and its copy {} is gone",
            place,
            saved.copy,
        )
        return True
    if not is_tracked and _is_vacant(root, saved.path):
        return _was_put_back(root, saved)
    logger.warning(
        "{} was moved away for an update that was killed, and it is not put back, because {}. "
        "Your version is saved until {}:{}",
        place,
        _why_not_put_back(root, saved, is_tracked),
        _deleted_on(saved.folder.stat().st_mtime),
        _way_back(root, saved),
    )
    return True


def _why_not_put_back(root: Path, saved: _SavedCopy, is_tracked: bool) -> str:
    if _is_behind_a_link(root, saved.path):
        return _LINK_ABOVE
    return "git tracks a file there now" if is_tracked else "something else is there now"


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
            "{} saved local file(s) are in {}; the next one is deleted on {}: {}. Ralph Workflow "
            "saved them before updates",
            len(remaining),
            store,
            _deleted_on(min(remaining.values())),
            _some_names(sorted({name for folder in remaining for name in _files_in(folder)})),
        )
