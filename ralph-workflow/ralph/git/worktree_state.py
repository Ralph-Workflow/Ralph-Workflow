from __future__ import annotations

import os
from errno import ENOENT
from pathlib import Path
from typing import Final

from ralph.git.operations import _resolve_gitdir_paths

_BRANCH_SET_ASIDE: Final = ("rebase-merge/head-name", "rebase-apply/head-name", "BISECT_START")
_STACKED_BRANCHES: Final = "rebase-merge/update-refs"
_BRANCHES: Final = b"refs/heads/"


def checkout_that_set_aside(repo_root: Path, main_path: Path, branch: str) -> Path | None:
    wanted = _BRANCHES + os.fsencode(branch)
    unreadable: OSError | None = None
    for folder in _state_folders(repo_root):
        try:
            if wanted in _branches_set_aside(folder):
                return _checkout_of(folder, main_path)
        except OSError as exc:
            unreadable = unreadable or exc
    if unreadable is not None:
        raise unreadable
    return None


def unreadable_worktree_state(repo_root: Path) -> Path | None:
    try:
        checkout_that_set_aside(repo_root, repo_root, "")
    except OSError as exc:
        name: object = exc.filename
        return Path(os.fsdecode(name)) if isinstance(name, str | bytes) else None
    except ValueError:
        return None
    return None


def _state_folders(repo_root: Path) -> list[Path]:
    gitdir, commondir = _resolve_gitdir_paths(repo_root)
    common = commondir or gitdir
    if common is None:
        raise ValueError(f"{repo_root} has no git folder")
    linked = common / "worktrees"
    return [common, *(sorted(linked.iterdir()) if linked.exists() else ())]


def _branches_set_aside(folder: Path) -> set[bytes]:
    head = _content(folder / "HEAD")
    if not head or head.startswith(b"ref:"):
        return set()
    started_on = [_content(folder / name).strip() for name in _BRANCH_SET_ASIDE]
    held = {_BRANCHES + name.removeprefix(_BRANCHES) for name in started_on if name}
    return held | set(_content(folder / _STACKED_BRANCHES).splitlines())


def _checkout_of(folder: Path, main_path: Path) -> Path:
    if folder.parent.name != "worktrees":
        return main_path
    link = _content(folder / "gitdir").strip()
    if not link:
        raise FileNotFoundError(ENOENT, "no link to the checkout", str(folder / "gitdir"))
    checkout = Path(os.fsdecode(link))
    return (checkout if checkout.is_absolute() else (folder / checkout).resolve()).parent


def _content(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return b""


__all__ = ["checkout_that_set_aside", "unreadable_worktree_state"]
