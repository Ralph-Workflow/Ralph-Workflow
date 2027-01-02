from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final

from ralph.git._own_repository import not_the_own_repository
from ralph.git.operations import _resolve_gitdir_paths
from ralph.git.saved_local_files import put_back_files
from ralph.pipeline.integration_observation import InProgressKind, read_in_progress_kind

if TYPE_CHECKING:
    from pathlib import Path

_NAMES: Final[dict[InProgressKind, str]] = {
    InProgressKind.MERGE: "a merge",
    InProgressKind.REBASE: "a rebase",
    InProgressKind.CHERRY_PICK: "a cherry-pick",
    InProgressKind.REVERT: "a revert",
    InProgressKind.AM: "git am",
    InProgressKind.SEQUENCER: "a series of commits",
}
_BISECT: Final = "a bisect"
_UNREADABLE: Final = "an operation that could not be read"
_NO_LINK: Final = "a checkout without a usable .git"
_NO_FOLDER: Final = "a checkout whose folder is gone"
_WAYS_OUT: Final[dict[str, str]] = {
    "a merge": "Finish it with `git merge --continue` or drop it with `git merge --abort`",
    "a rebase": "Finish it with `git rebase --continue` or drop it with `git rebase --abort`; "
    "`git rebase --quit` clears a broken leftover",
    "a cherry-pick": "Finish it with `git cherry-pick --continue` or drop it with "
    "`git cherry-pick --abort`",
    "a revert": "Finish it with `git revert --continue` or drop it with `git revert --abort`",
    "git am": "Finish it with `git am --continue` or drop it with `git am --abort`",
    "a series of commits": "Finish it with `git cherry-pick --continue` or "
    "`git revert --continue`; `git cherry-pick --quit` ends it and keeps what is there",
    _BISECT: "End it with `git bisect reset`",
    _UNREADABLE: "Make sure that the folder, its .git and everything in it is readable for you",
}
_REASONS: Final[dict[str, str]] = {
    name: f"{name} is open in the target's checkout; the checkout stays as it is until that ends"
    for name in _WAYS_OUT
}
_NO_LINK_REASON: Final = (
    "the .git in the target's checkout is missing or damaged; the checkout stays as it is until "
    "that is repaired"
)
_NO_FOLDER_REASON: Final = (
    "the folder of the target's checkout is gone; its branch stays as it is until git forgets that "
    "checkout or the folder is back"
)
HELD_BY_AN_OPERATION: Final[dict[str, str]] = {
    **{reason: f"{name} is open there. {_WAYS_OUT[name]}" for name, reason in _REASONS.items()},
    _NO_LINK_REASON: "the .git there is missing or damaged. `git worktree repair`, run in another "
    "checkout of the same repository, brings it back",
    _NO_FOLDER_REASON: "that folder is gone. If it will not come back, run `git worktree remove` "
    "with its path in another checkout of the same repository",
}


def _without_an_answer(root: Path) -> str:
    try:
        root.stat()
        if not os.access(root, os.X_OK):
            return _UNREADABLE
        gitdir, _commondir = _resolve_gitdir_paths(root)
        return _UNREADABLE if gitdir is not None and gitdir.is_dir() else _NO_LINK
    except FileNotFoundError:
        return _NO_FOLDER
    except (OSError, ValueError):
        return _UNREADABLE


def open_operation(root: Path) -> str:
    if not_the_own_repository(root):
        return _without_an_answer(root)
    kind = read_in_progress_kind(root)
    if not kind.is_known_good or kind.value is None:
        return _without_an_answer(root)
    if kind.value is not InProgressKind.NONE:
        return _NAMES[kind.value]
    try:
        gitdir, _commondir = _resolve_gitdir_paths(root)
        return _BISECT if gitdir is not None and (gitdir / "BISECT_LOG").exists() else ""
    except (OSError, ValueError):
        return _UNREADABLE


def held_by_an_operation(checkout: Path) -> str:
    return {**_REASONS, _NO_LINK: _NO_LINK_REASON, _NO_FOLDER: _NO_FOLDER_REASON}.get(
        open_operation(checkout), ""
    )


def put_back_when_nothing_is_open(root: Path) -> None:
    if not open_operation(root):
        put_back_files(root)


__all__ = [
    "HELD_BY_AN_OPERATION",
    "held_by_an_operation",
    "open_operation",
    "put_back_when_nothing_is_open",
]
