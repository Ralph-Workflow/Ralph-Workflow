from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ralph.git.merge import conflict_stage_entries, paths_with_conflict_markers

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

_DELETED: Final[str] = "was deleted, but both sides still have a version of it"
_EMPTIED: Final[str] = "is empty now"
_MARKED: Final[str] = "still has conflict markers or cannot be read as text"
_UNMERGED: Final[str] = "has no conflict markers, but git still lists it as unmerged"

_RESTORE: Final[str] = (
    "Ralph Workflow does not accept that as a resolution. Restore the merged file from the "
    "versions named with it, and keep what each side changed. Do not write new content only so "
    "that the file exists"
)
_ONE_SIDE: Final[str] = (
    "One side deleted these files and the other side changed them, and an earlier round left them "
    "empty. Delete them or keep the changed content; Ralph Workflow does not accept an empty file:"
)
_SIDES: Final[tuple[int, int]] = (2, 3)
_CONFIRM: Final[str] = (
    "These files were deleted in an earlier round, and Ralph Workflow did not accept that yet. "
    'If the deletion is right, declare it as described under "How to resolve". Otherwise '
    "restore the merged file from the versions named with it, and keep what each side "
    "changed. Do not write new content only so that the file exists:"
)
_INSTRUCTIONS: Final[dict[str, str]] = {
    _DELETED: f"These files were deleted in an earlier round. {_RESTORE}:",
    _EMPTIED: f"These files are empty after an earlier round. {_RESTORE}:",
    _MARKED: (
        "These files STILL contain conflict markers, or cannot be read as text. Resolve them "
        "completely this time. Every `<<<<<<<`, `=======` and `>>>>>>>` line must be gone:"
    ),
    _UNMERGED: (
        "These files have no conflict markers left, but git still lists them as unmerged. "
        "Check that each one holds the outcome you want:"
    ),
}


@dataclass(frozen=True)
class UnfinishedRound:
    root: Path
    index: int
    cap: int
    another_round: bool


def unresolved_reasons(root: Path, paths: Sequence[str]) -> dict[str, str]:
    marked = set(paths_with_conflict_markers(root, paths))
    return {path: _reason(root / path, marked=path in marked) for path in paths}


def _reason(target: Path, *, marked: bool) -> str:
    if marked:
        return _MARKED
    if not target.exists() and not target.is_symlink():
        return _DELETED
    if target.is_file() and not target.read_bytes().strip():
        return _EMPTIED
    return _UNMERGED


def round_feedback(
    root: Path, unresolved: Sequence[str], refused_deletions: Mapping[str, str]
) -> str:
    reasons = unresolved_reasons(root, [path for path in unresolved if path.strip()])
    if not reasons:
        return ""
    instructions = {**_INSTRUCTIONS, _DELETED: _CONFIRM} if refused_deletions else _INSTRUCTIONS
    stages = conflict_stage_entries(root, [*reasons])
    versions = {path: [side for side in _SIDES if side in stages.get(path, {})] for path in reasons}
    listed: dict[str, list[str]] = {}
    for path, reason in reasons.items():
        one_side = reason == _EMPTIED and len(versions[path]) == 1
        instruction = _ONE_SIDE if one_side else instructions[reason]
        refused = refused_deletions.get(path, "")
        entry = _entry(path, reason, versions[path]) + (
            f" (not accepted: {refused})" if refused else ""
        )
        listed.setdefault(instruction, []).append(entry)
    groups = "\n\n".join(
        f"{instruction}\n\n" + "\n".join(entries) for instruction, entries in listed.items()
    )
    return f"\n## Why this round exists\n\nAn earlier round left files unresolved.\n\n{groups}\n"


def _entry(path: str, reason: str, versions: Sequence[int]) -> str:
    if reason not in (_DELETED, _EMPTIED):
        return f"- `{path}`"
    if not versions:
        return f"- `{path}`: git named no separate versions of it; read both sides from history"
    return f"- `{path}`: " + ", ".join(f"`:{side}:{path}`" for side in versions)


__all__ = ["UnfinishedRound", "round_feedback", "unresolved_reasons"]
