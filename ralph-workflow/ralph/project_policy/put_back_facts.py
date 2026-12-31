from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import as_object_list, as_str, loads_json
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

__all__ = [
    "PUT_BACK_PATH",
    "RUN_TIMING",
    "forget_put_back_facts",
    "put_back_for_analysis",
    "put_back_for_development",
    "remember_put_back_facts",
]

type PutBack = tuple[str, str, str, str]

PUT_BACK_PATH: Final = ".agent/tmp/put_back_facts.json"
RUN_TIMING: Final = "a recorded run timing"
_SHOWN: Final = 10
_SHOWN_CHARS: Final = 300
_WHAT_STAYS: Final = (
    "An edit of such a fact stays only if its value is `RALPH-PENDING` before and after it and "
    "every digit in it is unchanged, also in the assumed date and in a command: name a command "
    "without digits, such as a script or a make target. "
)
_ERRORS: Final = (OSError, ValueError, TypeError, KeyError)


def _load(root: Path) -> list[PutBack]:
    try:
        entries = as_object_list(loads_json((root / PUT_BACK_PATH).read_text(encoding="utf-8")))
        notes: list[PutBack] = []
        for entry in entries:
            path, what, restored, undone = (as_str(part) for part in as_object_list(entry))
            if _still_put_back(root, path, restored):
                notes.append((path, what, restored, undone))
        return notes
    except FileNotFoundError:
        return []
    except _ERRORS as exc:
        logger.warning("{} cannot be read: {}", PUT_BACK_PATH, exc)
        return []


def remember_put_back_facts(root: Path, notes: Sequence[PutBack]) -> None:
    known = {
        (path, restored): (path, what, restored, undone)
        for path, what, restored, undone in (*_load(root), *notes)
    }
    kept: list[PutBack] = list(known.values())
    target = root / PUT_BACK_PATH
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        write_text_if_changed(DEFAULT_FILE_BACKEND, target, json.dumps(kept), encoding="utf-8")
    except OSError as exc:
        logger.warning("the next agent will not hear what was put back: {}", exc)


def forget_put_back_facts(root: Path) -> None:
    try:
        (root / PUT_BACK_PATH).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("{} stays: {}", PUT_BACK_PATH, exc)


def _still_put_back(root: Path, path: str, restored: str) -> bool:
    try:
        return restored in (root / path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return False


def _notice(root: Path, request: str) -> str:
    notes = _load(root)
    if not notes:
        return ""
    listed = [
        f"- `{path}`, {what}. The edit was: {undone.strip()[:_SHOWN_CHARS]}"
        for path, what, _restored, undone in notes[-_SHOWN:]
    ]
    if len(notes) > len(listed):
        listed.append(f"- and {len(notes) - len(listed)} more, listed in `{PUT_BACK_PATH}`")
    return "\n".join(
        (
            "## POLICY LINES THAT RALPH WORKFLOW PUT BACK",
            "",
            "Before commit review, Ralph Workflow undid these edits, so the files hold the "
            "earlier lines even if a result says otherwise. Development may not change a "
            "recorded budget, cost floor, overage or run timing.",
            "",
            *listed,
            "",
            "Making the same edit again has the same outcome. "
            f"{'' if all(note[1] == RUN_TIMING for note in notes) else _WHAT_STAYS}{request}",
        )
    )


def put_back_for_development(root: Path) -> str:
    return _notice(
        root,
        "Leave the figure, make the rest of the change in a way that stays, and say in your "
        "result what could not be changed.",
    )


def put_back_for_analysis(root: Path) -> str:
    return _notice(
        root,
        "Judge the files as they are. Don't ask for an edit that would be put back again; if a "
        "project check needs one, say so in your decision and ask for a way that stays.",
    )
