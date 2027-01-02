from __future__ import annotations

import stat
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Final

from ralph.git._said_once import stop_saying, warn_once
from ralph.git.merge_obstructions import PATHS_PER_CALL, listed_paths, paths_identical_to
from ralph.git.saved_local_files import SAVE_FAILURES, SavedFiles, save_files
from ralph.git.subprocess_runner import run_git

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

__all__ = [
    "LocalFileNotSavedError",
    "local_files_out_of_the_way",
    "save_before_fast_forward",
    "save_ignored_files",
    "would_replace_ignored_files",
]

_OWN_FOLDER: Final = ".agent"
_NOT_SAVED: Final = "a local file that git does not track could not be saved, so the update waits"
_NOT_MOVED: Final = "local files stay where they are"
_NOT_UPDATED: Final = "the folder is not updated"
_staying: ContextVar[frozenset[Path]] = ContextVar("ralph_files_that_stay", default=frozenset())


class LocalFileNotSavedError(RuntimeError):
    pass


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


def _places(root: Path, incoming: str, *, replays_own_commits: bool) -> list[str]:
    written = _written_paths(root, incoming, replays_own_commits=replays_own_commits)
    return sorted({place for path in written if (place := _in_the_way(root, path)) is not None})


def _untracked(root: Path, step: str, places: Sequence[str], *kind: str) -> list[str]:
    listing = ("--literal-pathspecs", "ls-files", "--others", *kind, "-z")
    found: list[str] = []
    for start in range(0, len(places), PATHS_PER_CALL):
        found += listed_paths(root, step, *listing, "--", *places[start : start + PATHS_PER_CALL])
    return found


def _replaced_files(
    root: Path, incoming: str, places: Sequence[str], *, untracked_too: bool = False
) -> list[str]:
    only_ignored = () if untracked_too else ("--ignored", "--exclude-standard")
    ignored = _untracked(root, "ignored", places, *only_ignored)
    ignored = _without_repositories(root, ignored, places)
    files = [path for path in ignored if not (root / path).is_symlink()]
    same = frozenset(paths_identical_to(root, incoming, files))
    return [path for path in ignored if path not in same]


def would_replace_ignored_files(root: Path, incoming: str) -> bool:
    try:
        places = _places(root, incoming, replays_own_commits=False)
        return bool(_replaced_files(root, incoming, places))
    except SAVE_FAILURES:
        return True


def _fast_forward_is_refused(root: Path, incoming: str, places: Sequence[str]) -> bool:
    stashes = ("config", "-z", "--type=bool", "--default", "false", "--get", "merge.autoStash")
    if "".join(listed_paths(root, "autostash", *stashes)).strip() == "true":
        return False
    if not _something_is_in_the_way(root, incoming, places):
        return False
    update = ("read-tree", "-n", "-m", "-u", "HEAD", incoming)
    return run_git(update, cwd=root, label="ignored-files:try-update").returncode != 0


def _something_is_in_the_way(root: Path, incoming: str, places: Sequence[str]) -> bool:
    if any(
        not path.endswith("/")
        for path in _untracked(root, "in-the-way", places, "--exclude-standard")
    ):
        return True
    names = ("diff", "--no-ext-diff", "--no-renames", "--ignore-submodules=all", "--name-only")
    present = (*names, "--diff-filter=d", "-z")
    edited = listed_paths(root, "edited", *present, "HEAD", "--")
    unlike_incoming = listed_paths(root, "staged", *names, "-z", "--cached", incoming, "--")
    changed = listed_paths(root, "changed", *names, "-z", "HEAD", incoming, "--")
    return not set(edited).isdisjoint(set(unlike_incoming).intersection(changed))


def save_ignored_files(
    root: Path,
    incoming: str,
    *,
    replays_own_commits: bool = False,
    untracked_too: bool = False,
) -> str:
    try:
        places = _places(root, incoming, replays_own_commits=replays_own_commits)
        replaced = _replaced_files(root, incoming, places, untracked_too=untracked_too)
        staying = sorted(_staying.get().intersection(root / path for path in replaced))
        if staying:
            raise RuntimeError(f"{staying[0]} could not be moved away")
        saved = save_files(root, replaced)
    except SAVE_FAILURES as exc:
        return _wait(root, exc)
    stop_saying(_NOT_UPDATED, root)
    saved.announce()
    return ""


def save_before_fast_forward(root: Path, incoming: str) -> SavedFiles | None:
    try:
        places = _places(root, incoming, replays_own_commits=False)
        replaced = _replaced_files(root, incoming, places)
        if replaced and _fast_forward_is_refused(root, incoming, places):
            return None
        saved = save_files(root, replaced)
    except SAVE_FAILURES as exc:
        raise LocalFileNotSavedError(_wait(root, exc)) from exc
    stop_saying(_NOT_UPDATED, root)
    return saved


@contextmanager
def local_files_out_of_the_way(root: Path, incoming: str) -> Iterator[None]:
    try:
        places = _places(root, incoming, replays_own_commits=False)
        saved = save_files(root, _replaced_files(root, incoming, places, untracked_too=True))
    except SAVE_FAILURES as exc:
        warn_once(
            _NOT_MOVED,
            root,
            f"{root}: local files that git does not track stay where they are, and incoming "
            f"commits with a file at the same place wait: {exc}",
        )
        saved = SavedFiles(root)
    else:
        stop_saying(_NOT_MOVED, root)
    with saved.taken_away() as stayed:
        token = _staying.set(frozenset(root / path for path in stayed))
        try:
            yield
        finally:
            _staying.reset(token)


def _wait(root: Path, exc: Exception) -> str:
    why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
    reason = f"{_NOT_SAVED}: {why}"
    warn_once(_NOT_UPDATED, root, f"{root} is not updated for now: {reason}")
    return reason
