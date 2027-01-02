from __future__ import annotations

import hashlib
import re
from contextlib import suppress
from typing import TYPE_CHECKING, Final, NamedTuple

from loguru import logger

from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.merge import is_ancestor
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.pipeline._auto_integrate_recovery_git_state import common_git_dir
from ralph.pipeline.gate_checked_commit import in_a_checkout

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["GatePass", "clean_passes", "note_gate_pass", "passed_on_an_ancestor"]

_DIRECTORY: Final = "ralph/gate-passes"
_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_MOST_KEPT: Final = 50
_CLEAN: Final = "clean checkout"
_LOOKUP_TIMEOUT_SECONDS: Final = 30.0
_UNREADABLE: Final[tuple[type[Exception], ...]] = (
    *GIT_FAILURES,
    OSError,
    RuntimeError,
    ValueError,
)


class GatePass(NamedTuple):
    commit: str
    tree: str
    at: float
    worktree: str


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


def note_gate_pass(root: Path, commit: str, command: str, *, clean: bool = False) -> None:
    try:
        notes = _notes_of(root, command)
        if notes is None or not _COMMIT.fullmatch(commit):
            return
        notes.mkdir(parents=True, exist_ok=True)
        if clean:
            write_text_if_changed(
                DEFAULT_FILE_BACKEND, notes / commit, f"{_CLEAN}\n{root}\n", encoding="utf-8"
            )
            (notes / commit).touch()
        elif not (notes / commit).exists():
            (notes / commit).touch()
        for old in _newest_first(notes)[_MOST_KEPT:]:
            old.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Other worktrees will not learn that the verify command passed: {}", exc)


def clean_passes(root: Path, command: str) -> list[GatePass]:
    try:
        notes = _notes_of(root, command) if in_a_checkout(root) else None
        newest = _newest_first(notes) if notes is not None else []
        clean: dict[str, tuple[float, str]] = {}
        for note in newest:
            proof, _, worktree = note.read_text(encoding="utf-8").partition("\n")
            if proof == _CLEAN and (at := _modified(note)) > 0:
                clean[note.name] = at, worktree.strip()
        if not clean:
            return []
        known = run_git(
            ("log", "--no-walk=unsorted", "--ignore-missing", "--format=%H %T", *clean),
            cwd=root,
            label="gate-pass-trees",
            options=GitRunOptions(timeout=_LOOKUP_TIMEOUT_SECONDS),
        )
    except _UNREADABLE as exc:
        logger.warning("The clean passes of the verify command could not be read: {}", exc)
        return []
    pairs = [line.split() for line in known.stdout.splitlines()] if known.returncode == 0 else []
    return [GatePass(commit, tree, *clean[commit]) for commit, tree in pairs]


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
