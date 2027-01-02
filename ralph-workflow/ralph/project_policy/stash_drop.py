from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._held_back_state import worktree_git_dir
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.tools._exec_output_spill import open_spill_file
from ralph.project_policy.landing_lock import STATE_FOLDER, closed_by_all

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["drop_stash", "put_back_wrongly_dropped"]

_DROPPED: Final = "dropped-"
_DROP_ATTEMPTS: Final = 3
_FOLDER: Final = re.compile(rf"{_DROPPED}[0-9a-f]{{40,64}}-[0-9a-f]{{32}}")
_NAMED: Final = re.compile(r"\(([0-9a-f]{40,64})\)")


def _output(root: Path, step: str, *args: str) -> str:
    result = run_git(args, cwd=root, label=f"policy-round:{step}")
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip()[:200])
    return result.stdout


def _listed(root: Path) -> list[str]:
    return _output(root, "list", "stash", "list", "--format=%H").split()


def _return(root: Path, sha: str) -> None:
    if sha in _listed(root):
        return
    subject = _output(root, "read-dropped", "log", "-1", "--format=%s", sha).strip()
    _output(root, "return-dropped", "stash", "store", "-m", subject, sha)


def _dropped(root: Path, sha: str) -> bool:
    git_dir = worktree_git_dir(root)
    if git_dir is None:
        raise RuntimeError(f"{root} has no readable .git")
    listed = _listed(root)
    if sha not in listed:
        return True
    folder = git_dir / STATE_FOLDER / f"{_DROPPED}{sha}-{uuid.uuid4().hex}"
    note, said = open_spill_file(folder)
    with said:
        result = run_git(
            ("stash", "drop", f"stash@{{{listed.index(sha)}}}"),
            cwd=root,
            label="policy-round:drop-restored",
            options=GitRunOptions(stdout_fd=said.fileno()),
        )
    other = _other_in(note, sha)
    if other:
        _return(root, other)
    _remove(note)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip()[:200])
    return not other


def _remove(note: Path) -> None:
    try:
        note.unlink(missing_ok=True)
        note.parent.rmdir()
    except OSError as exc:
        logger.warning("{} is not needed any more, but could not be deleted: {}", note.parent, exc)


def _other_in(note: Path, own: str) -> str:
    named = _NAMED.search(note.read_text(encoding="utf-8"))
    dropped = "" if named is None else str(named.group(1))
    return "" if dropped == own else dropped


def drop_stash(root: Path, sha: str) -> bool:
    return any(_dropped(root, sha) for _attempt in range(_DROP_ATTEMPTS))


def _remove_empty_folders(state: Path) -> None:
    for folder in state.glob(f"{_DROPPED}*"):
        if not _FOLDER.fullmatch(folder.name) or folder.is_symlink():
            continue
        try:
            if not any(folder.iterdir()):
                folder.rmdir()
        except OSError as exc:
            logger.warning("{} is empty, but could not be deleted: {}", folder, exc)


def put_back_wrongly_dropped(root: Path) -> None:
    git_dir = worktree_git_dir(root)
    if git_dir is None:
        return
    _remove_empty_folders(git_dir / STATE_FOLDER)
    for note in sorted((git_dir / STATE_FOLDER).glob(f"{_DROPPED}*/*")):
        if not closed_by_all(note):
            continue
        other = _other_in(note, note.parent.name.removeprefix(_DROPPED).partition("-")[0])
        if other:
            _return(root, other)
            logger.warning(
                "a stopped run had removed the stash {} of another worktree; it is back in the list",
                other,
            )
        _remove(note)
