from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import as_mapping
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed
from ralph.skills._agent_paths import _SKILL_ROOT_PREFIXES

if TYPE_CHECKING:
    from pathlib import Path

_NOTE: Final[str] = ".agent/tmp/own_skill_commit.json"
_ONE_PARENT: Final[int] = 2
SKILL_UPDATE_IS_AMONG_THE_CHANGES: Final[str] = (
    " Ralph Workflow's own skill update is among the changes since the last passing check."
)


@dataclass(frozen=True)
class _SkillCommits:
    made: str = ""
    unchecked: str = ""


def _load(root: Path) -> _SkillCommits:
    try:
        raw: object = json.loads((root / _NOTE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _SkillCommits()
    try:
        fields = as_mapping(raw, field="own skill commit")
    except TypeError:
        return _SkillCommits()
    return _SkillCommits(str(fields.get("made", "")), str(fields.get("unchecked", "")))


def _save(root: Path, commits: _SkillCommits) -> None:
    note = root / _NOTE
    fields: dict[str, str] = {"made": commits.made, "unchecked": commits.unchecked}
    try:
        note.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text_if_changed(
            DEFAULT_FILE_BACKEND,
            note,
            json.dumps(fields),
            tmp_path=note.with_suffix(".tmp"),
        )
    except OSError as exc:
        logger.warning("Ralph Workflow could not note its skill commit: {}", exc)


def note_own_skill_commit(root: Path, commit: str) -> None:
    _save(root, replace(_load(root), made=commit))


def _git_answer(root: Path, *args: str) -> str:
    result = run_git(args, cwd=root, label="own-skill-commit")
    return result.stdout.strip("\n") if result.returncode == 0 else ""


def _paths(answer: str) -> list[str]:
    return [path for path in answer.split("\0") if path]


def _changed_by(root: Path, commit: str) -> list[str]:
    names = ("diff-tree", "-r", "--no-commit-id", "--no-renames", "--name-only", "-z", commit)
    return _paths(_git_answer(root, *names))


def tree_before_own_skill_commit(root: Path, commit: str) -> str:
    if not commit or _load(root).made != commit:
        return ""
    if len(_git_answer(root, "rev-list", "--parents", "-n", "1", commit).split()) != _ONE_PARENT:
        return ""
    changed = _changed_by(root, commit)
    if not changed or not all(path.startswith(tuple(_SKILL_ROOT_PREFIXES)) for path in changed):
        return ""
    return _git_answer(root, "rev-parse", f"{commit}^1^{{tree}}")


def note_unchecked_skill_commit(root: Path, commit: str) -> None:
    _save(root, replace(_load(root), unchecked=commit))


def still_contains_unchecked_skill_commit(root: Path, commit: str) -> bool:
    unchecked = _load(root).unchecked
    updated = _changed_by(root, unchecked) if unchecked else []
    if not updated:
        return False
    names = ("diff-tree", "-r", "--name-only", "-z", f"{unchecked}^1", commit, "--", *updated)
    return bool(_paths(_git_answer(root, *names)))


def forget_unchecked_skill_commit(root: Path) -> None:
    commits = _load(root)
    if commits.unchecked:
        _save(root, replace(commits, unchecked=""))


__all__ = [
    "SKILL_UPDATE_IS_AMONG_THE_CHANGES",
    "forget_unchecked_skill_commit",
    "note_own_skill_commit",
    "note_unchecked_skill_commit",
    "still_contains_unchecked_skill_commit",
    "tree_before_own_skill_commit",
]
