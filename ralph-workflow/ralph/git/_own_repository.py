from __future__ import annotations

import os
import re
import shlex
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._lock_paths import find_git_dirs
from ralph.git._run_git_lock_recovery import git_subcommand
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["folder_with_git", "not_the_own_repository", "remember_repository", "why_not_to_run"]

_CHANGING: Final = frozenset(
    {
        "add",
        "am",
        "apply",
        "branch",
        "checkout",
        "checkout-index",
        "cherry-pick",
        "clean",
        "commit",
        "config",
        "fetch",
        "gc",
        "merge",
        "mv",
        "notes",
        "pack-refs",
        "prune",
        "pull",
        "push",
        "read-tree",
        "rebase",
        "reset",
        "restore",
        "revert",
        "rm",
        "stash",
        "submodule",
        "switch",
        "symbolic-ref",
        "tag",
        "update-index",
        "update-ref",
        "worktree",
    }
)
_OTHER_CONFIG_OR_READ: Final = (
    "--global",
    "--system",
    "--file",
    "-f",
    "--get",
    "--list",
    "-l",
)
_ASKS_FOR_GIT_DIR: Final = frozenset(
    {"--absolute-git-dir", "--git-common-dir", "--git-dir", "--git-path"}
)
_NAMES_A_COMMIT: Final = re.compile(rb"ref:\s*refs/|[0-9a-fA-F]{40}")
_NOTED: Final = re.compile(rb"\.|\.\.(/\.\.)*")
_NOT_THERE: Final = (
    FileNotFoundError,
    IsADirectoryError,
    NotADirectoryError,
    PermissionError,
)
_NOTE: Final = Path(".agent") / "repository-of-the-run"


def _only_reads(subcommand: str, rest: Sequence[str]) -> bool:
    words = [arg for arg in rest if not arg.startswith("-")]
    return {
        "apply": "--numstat" in rest or "--check" in rest,
        "branch": not words or "--list" in rest,
        "config": any(arg.startswith(_OTHER_CONFIG_OR_READ) for arg in rest),
        "stash": words[:1] in (["list"], ["show"]),
        "symbolic-ref": len(words) == 1 and not {"-d", "--delete"} & set(rest),
        "worktree": words[:1] == ["list"],
    }.get(subcommand, False)


def _is_repository(git: Path) -> bool:
    head = git / "HEAD"
    try:
        target = str(head.readlink())
    except OSError:
        try:
            named = _NAMES_A_COMMIT.match(DEFAULT_FILE_BACKEND.read_bytes(head)) is not None
        except _NOT_THERE:
            return False
    else:
        named = target.startswith("refs/")
    shared = git
    with suppress(*_NOT_THERE):
        shared = git / os.fsdecode(DEFAULT_FILE_BACKEND.read_bytes(git / "commondir")).strip()
    return named and all(os.access(shared / part, os.X_OK) for part in ("objects", "refs"))


def _has_git(folder: Path) -> bool:
    git = folder / ".git"
    if _is_repository(git):
        return True
    try:
        DEFAULT_FILE_BACKEND.read_bytes(git)
    except _NOT_THERE:
        return False
    return True


def folder_with_git(folder: Path) -> Path | None:
    start = folder.resolve()
    return next(
        (place for place in (start, *start.parents) if _has_git(place) or _is_repository(place)),
        None,
    )


def remember_repository(folder: Path) -> None:
    top = folder_with_git(folder)
    if top is None or not_the_own_repository(folder):
        return
    note = folder / _NOTE
    try:
        note.parent.mkdir(exist_ok=True)
        atomic_write_text_if_changed(
            DEFAULT_FILE_BACKEND,
            note,
            os.path.relpath(top, folder.resolve()),
            tmp_path=note.with_name(f"{note.name}.tmp"),
        )
    except OSError as exc:
        logger.warning("Could not note which repository {} belongs to: {}", folder, exc)


def _identity(folder: Path) -> tuple[int, int] | None:
    try:
        status = folder.stat()
    except OSError:
        return None
    return status.st_dev, status.st_ino


def _registered_among(places: Sequence[Path], common_dir: Path) -> set[Path]:
    known = {_identity(place) for place in places}
    found: set[Path] = set()
    for entry in DEFAULT_FILE_BACKEND.glob(common_dir / "worktrees", "*/gitdir"):
        with suppress(FileNotFoundError):
            written = os.fsdecode(DEFAULT_FILE_BACKEND.read_bytes(entry)).strip()
            worktree = (entry.parent / written).parent
            identity = _identity(worktree)
            if identity in known or (identity is None and ".." in worktree.parts):
                found.add(worktree.resolve())
    return found


def not_the_own_repository(folder: Path) -> str:
    start = folder.resolve()
    top = folder_with_git(start)
    if top is None or top == start:
        return ""
    private, shared = (find_git_dirs(top) if _has_git(top) else None) or (top, None)
    between = [place for place in (start, *start.parents) if place.is_relative_to(top)][:-1]
    registered = _registered_among(between, shared or private)
    for place in between:
        reason = (
            _lost_worktree(place, top) if place in registered else _other_than_noted(place, top)
        )
        if reason:
            return reason
    return ""


def _worktree_command(top: Path, *words: str) -> str:
    return shlex.join(("git", "-C", str(top), "worktree", *words))


def _lost_worktree(place: Path, top: Path) -> str:
    return (
        f"{place} is a worktree of {top}, but its .git is missing or damaged, so git would work on "
        f"{top} instead. The files are still there; `{_worktree_command(top, 'repair')}` brings the "
        f".git back. If {place} is no longer meant to be a worktree, move it away, run "
        f"`{_worktree_command(top, 'remove', str(place))}`, move it back and delete "
        f"{place / _NOTE} if that file exists"
    )


def _other_than_noted(place: Path, top: Path) -> str:
    note = place / _NOTE
    deleting = (
        f"If {place} belongs to {top} on purpose, delete {note}: Ralph Workflow then commits to "
        f"{top} and resets files there"
    )
    try:
        written = DEFAULT_FILE_BACKEND.read_bytes(note)
    except (FileNotFoundError, NotADirectoryError):
        return ""
    except (IsADirectoryError, PermissionError):
        written = b""
    if _NOTED.fullmatch(written) is None:
        return (
            f"{note}, which says to which repository the run in {place} belongs, is damaged, and "
            f"{place} has no .git of its own. {deleting}"
        )
    noted = (place / os.fsdecode(written)).resolve()
    if noted == top or not noted.is_relative_to(top):
        return ""
    return (
        f"the run in {place} belongs to the repository in {noted}, but the .git there is missing "
        f"or damaged, so git would work on {top} instead. The files are still there. If {noted} "
        f"was a worktree, try `{_worktree_command(top, 'repair')}` first; otherwise bring its .git "
        f"back, for example from a backup. {deleting}"
    )


def why_not_to_run(args: Sequence[str], folder: Path) -> str:
    subcommand = git_subcommand(args)
    if subcommand is None:
        return ""
    rest = args[list(args).index(subcommand) + 1 :]
    finds_git_dir = subcommand == "rev-parse" and not _ASKS_FOR_GIT_DIR.isdisjoint(rest)
    changes = subcommand in _CHANGING and not _only_reads(subcommand, rest)
    if not finds_git_dir and not changes:
        return ""
    try:
        reason = not_the_own_repository(folder)
    except OSError as exc:
        reason = f"it could not check which repository {folder} belongs to ({exc})"
    return f"Ralph Workflow did not run `git {subcommand}`: {reason}" if reason else ""
