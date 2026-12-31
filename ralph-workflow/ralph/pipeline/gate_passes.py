from __future__ import annotations

import hashlib
import re
from contextlib import suppress
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.merge import is_ancestor
from ralph.pipeline._auto_integrate_recovery_git_state import common_git_dir

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["note_gate_pass", "passed_on_an_ancestor"]

_DIRECTORY: Final = "ralph/gate-passes"
_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_MOST_KEPT: Final = 50


def _notes_of(root: Path, command: str) -> Path | None:
    common_dir = common_git_dir(root)
    if common_dir is None:
        return None
    return common_dir / _DIRECTORY / hashlib.sha256(command.encode("utf-8")).hexdigest()


def _modified(note: Path) -> float:
    with suppress(OSError):
        return note.stat().st_mtime
    return 0.0


def _newest_first(notes: Path) -> list[Path]:
    if not notes.is_dir():
        return []
    named = [note for note in notes.iterdir() if _COMMIT.fullmatch(note.name)]
    return sorted(named, key=_modified, reverse=True)


def note_gate_pass(root: Path, commit: str, command: str) -> None:
    try:
        notes = _notes_of(root, command)
        if notes is None or not _COMMIT.fullmatch(commit):
            return
        notes.mkdir(parents=True, exist_ok=True)
        (notes / commit).touch()
        for old in _newest_first(notes)[_MOST_KEPT:]:
            old.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Other worktrees will not learn that the verify command passed: {}", exc)


def passed_on_an_ancestor(root: Path, commit: str, command: str) -> bool:
    try:
        notes = _notes_of(root, command)
        passed = _newest_first(notes) if notes is not None else []
        if not _COMMIT.fullmatch(commit) or any(note.name == commit for note in passed):
            return False
        return any(is_ancestor(root, note.name, commit) for note in passed)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("The verify passes of other worktrees could not be read: {}", exc)
        return False
