from __future__ import annotations

import hashlib
import os
import shlex
import stat
from collections import deque
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.merge_obstructions import PATHS_PER_CALL, listed_paths, paths_identical_to
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.process.manager import SubprocessError
from ralph.workspace._whole_write import copy_whole_file
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

__all__ = ["LocalFileNotSavedError", "name_saved_files", "save_ignored_files"]

_STORE: Final = "ralph-saved-files"
_KEPT_FOR: Final = timedelta(days=90)
_OWN_FOLDER: Final = ".agent"
_PRIVATE: Final = 0o700
_KEY_LENGTH: Final = 16
_SHOWN_FILES: Final = 5
_NOT_SAVED: Final = "a local file that git does not track could not be saved, so the update waits"
_waiting: deque[tuple[Path, str]] = deque(maxlen=64)
_FAILURES: Final = (SubprocessError, OSError, RuntimeError, ValueError)


class LocalFileNotSavedError(RuntimeError):
    pass


def _store_of(root: Path) -> Path:
    asked = listed_paths(root, "store", "rev-parse", "--git-common-dir")
    return (root / "".join(asked).removesuffix("\n")).resolve() / _STORE


def _written_paths(root: Path, incoming: str, *, replays_own_commits: bool) -> list[str]:
    names = ("--no-renames", "--name-only", "-z")
    not_tracked_here = ("diff-index", "--cached", "--diff-filter=D", *names)
    revision = ("--end-of-options", incoming, "--")
    written = listed_paths(root, "incoming", *not_tracked_here, *revision)
    if replays_own_commits:
        added = ("log", "--format=", "--diff-filter=A", *names)
        own = ("--end-of-options", f"{incoming}..HEAD", "--")
        written += listed_paths(root, "own-commits", *added, *own)
    return [path for path in written if Path(path).parts[0] != _OWN_FOLDER]


def _in_the_way(root: Path, path: str) -> str | None:
    for place in reversed([path, *(str(above) for above in list(Path(path).parents)[:-1])]):
        try:
            mode = (root / place).lstat().st_mode
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(mode):
            return place
    return path


def _without_repositories(root: Path, ignored: Sequence[str], places: Sequence[str]) -> list[str]:
    files = [path for path in ignored if not path.endswith("/")]
    for repository in (path for path in ignored if path.endswith("/")):
        inside = [place for place in places if place.startswith(repository)]
        if not inside:
            raise RuntimeError(
                f"{root / repository} is a git repository of its own, and incoming commits have a "
                "file with that name. Ralph Workflow does not move or copy a repository. Move or "
                "remove the folder; the update then happens by itself"
            )
        files += inside
    return files


def _replaced_files(
    root: Path, incoming: str, *, replays_own_commits: bool, untracked_too: bool
) -> list[str]:
    written = _written_paths(root, incoming, replays_own_commits=replays_own_commits)
    places = sorted({place for path in written if (place := _in_the_way(root, path)) is not None})
    only_ignored = () if untracked_too else ("--ignored", "--exclude-standard")
    ignored: list[str] = []
    for start in range(0, len(places), PATHS_PER_CALL):
        ignored += listed_paths(
            root,
            "ignored",
            "--literal-pathspecs",
            "ls-files",
            "--others",
            *only_ignored,
            "-z",
            "--",
            *places[start : start + PATHS_PER_CALL],
        )
    ignored = _without_repositories(root, ignored, places)
    files = [path for path in ignored if not (root / path).is_symlink()]
    same = frozenset(paths_identical_to(root, incoming, files))
    return [path for path in ignored if path not in same]


def _key(source: Path, path: str) -> str:
    mode = source.lstat().st_mode
    digest = hashlib.sha256(f"{path}\0{mode:o}\0".encode(errors="surrogateescape"))
    if stat.S_ISLNK(mode):
        digest.update(os.fsencode(source.readlink()))
    else:
        with source.open("rb") as content:
            digest.update(hashlib.file_digest(content, "sha256").digest())
    return digest.hexdigest()[:_KEY_LENGTH]


def _save(root: Path, store: Path, path: str) -> Path | None:
    source = root / path
    folder = store / _key(source, path)
    target = folder / path
    if target.is_symlink() or target.exists():
        os.utime(folder)
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        target.symlink_to(source.readlink())
    else:
        copy_whole_file(DEFAULT_FILE_BACKEND, source, target)
    return target


def _deleted_on(saved_at: float) -> str:
    return (datetime.fromtimestamp(saved_at, UTC) + _KEPT_FOR).date().isoformat()


def _tell(root: Path, saved: Sequence[tuple[str, Path]]) -> None:
    lines = [
        f"\n- {path}: compare with `{shlex.join(('diff', str(copy), str(root / path)))}`, "
        f"take yours back with `{shlex.join(('cp', '-pP', str(copy), str(root / path)))}`"
        for path, copy in saved[:_SHOWN_FILES]
    ]
    more = len(saved) - _SHOWN_FILES
    logger.warning(
        "{} local file(s) in {} that git does not track are replaced, because incoming commits "
        "have files at the same place. Your versions are saved until {}. Git tracks these files from now on, "
        "so do not commit private content in them.{}{}",
        len(saved),
        root,
        _deleted_on(datetime.now(UTC).timestamp()),
        "".join(lines),
        f"\n- and {more} more in {saved[0][1].parents[1]}" if more > 0 else "",
    )


def save_ignored_files(
    root: Path,
    incoming: str,
    *,
    replays_own_commits: bool = False,
    untracked_too: bool = False,
) -> str:
    reason = _reason_to_wait(
        root, incoming, replays_own_commits=replays_own_commits, untracked_too=untracked_too
    )
    told = tuple(_waiting)
    if not reason:
        for entry in (entry for entry in told if entry[0] == root):
            with suppress(ValueError):
                _waiting.remove(entry)
    elif (root, reason) not in told:
        _waiting.append((root, reason))
        logger.warning(
            "{} is not updated for now: {}. If a run lands its work in this checkout, its new "
            "commits are not pushed until then either",
            root,
            reason,
        )
    return reason


def _reason_to_wait(
    root: Path, incoming: str, *, replays_own_commits: bool, untracked_too: bool
) -> str:
    saved: list[tuple[str, Path]] = []
    path = ""
    try:
        replaced = _replaced_files(
            root, incoming, replays_own_commits=replays_own_commits, untracked_too=untracked_too
        )
        if not replaced:
            return ""
        store = _store_of(root)
        store.mkdir(mode=_PRIVATE, exist_ok=True)
        for path in replaced:
            copy = _save(root, store, path)
            if copy is not None:
                saved.append((path, copy))
    except _FAILURES as exc:
        why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        return f"{_NOT_SAVED}: {f'{path}: ' if path else ''}{why}"
    finally:
        if saved:
            _tell(root, saved)
    return ""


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
    except _FAILURES as exc:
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
