from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Final
from uuid import uuid4

from loguru import logger

from ralph.checked_accessors import (
    as_bool,
    as_int,
    as_object_dict,
    as_object_list,
    as_str,
    loads_json,
)
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    ChangedFiles = Callable[[str, str], int | None]

__all__ = [
    "begin_agent_work",
    "prompt_naming_the_move",
    "record_checkout_move",
    "take_untold_move",
]

_WORK: Final = ".agent/tmp/checkout_moves.json"
_UNTOLD: Final = ".agent/tmp/checkout_move_untold.json"
_PROMPT: Final = ".agent/tmp/prompt_after_checkout_move.md"
_SHOWN_SHA_CHARS: Final = 7
_FILES_UNKNOWN: Final = -1
_STARTS_A_ROUND: Final = "execution"
_REVIEWS: Final = "analysis"
_UNREADABLE: Final = (OSError, ValueError, TypeError, KeyError)


@dataclass(frozen=True)
class _Move:
    old: str
    new: str
    moved_at: str
    files: int
    times: int = 1

    @property
    def _route(self) -> str:
        old, new = self.old[:_SHOWN_SHA_CHARS], self.new[:_SHOWN_SHA_CHARS]
        return f"moved this checkout from {old} to {new}"

    @property
    def _changed(self) -> str:
        if self.files == _FILES_UNKNOWN:
            return "the number of changed files is unknown"
        return f"{self.files} file{'' if self.files == 1 else 's'} changed"

    @property
    def _list_command(self) -> str:
        return f"`git diff --name-only {self.old[:_SHOWN_SHA_CHARS]} {self.new[:_SHOWN_SHA_CHARS]}`"

    @property
    def to_the_agent_at_work(self) -> str:
        return (
            f"Ralph Workflow {self._route} at {self.moved_at} to "
            f"include work landed by other worktrees: {self._changed}. Your uncommitted changes were "
            "kept. Files you read earlier may have changed. A check that was running at that time "
            "proves neither commit, so run it again. New check failures in those files "
            f"({self._list_command}) came with that commit, not from your edits. "
            "Finish your own task first."
        )

    @property
    def to_the_reviewer(self) -> str:
        when = (
            f"at {self.moved_at}"
            if self.times == 1
            else f"in {self.times} moves, the last at {self.moved_at}"
        )
        return (
            f"During the work you review, Ralph Workflow {self._route} {when}: {self._changed}. "
            "These are changes from others, not by the developer whose work you review. "
            f"{self._list_command} lists them; check failures that came with them are not this "
            "developer's."
        )


@dataclass(frozen=True)
class _Work:
    phase: str
    reviews: bool = False
    earlier: tuple[_Move, ...] = ()
    this_round: tuple[_Move, ...] = ()
    now: tuple[_Move, ...] = ()

    @property
    def notices(self) -> list[str]:
        earlier = [move.to_the_reviewer for move in self.earlier if move.files]
        return [
            *(earlier if self.reviews else ()),
            *(move.to_the_agent_at_work for move in self.now if move.files),
        ]


def _move_of(value: object) -> _Move:
    fields: dict[str, object] = as_object_dict(value)
    return _Move(
        old=as_str(fields["old"]),
        new=as_str(fields["new"]),
        moved_at=as_str(fields["moved_at"]),
        files=as_int(fields["files"]),
        times=as_int(fields["times"]),
    )


def _moves_of(value: object) -> tuple[_Move, ...]:
    return tuple(_move_of(move) for move in as_object_list(value))


def _read(path: Path) -> _Work | None:
    try:
        fields: dict[str, object] = as_object_dict(loads_json(path.read_text(encoding="utf-8")))
        return _Work(
            phase=as_str(fields["phase"]),
            reviews=as_bool(fields["reviews"]),
            earlier=_moves_of(fields["earlier"]),
            this_round=_moves_of(fields["this_round"]),
            now=_moves_of(fields["now"]),
        )
    except FileNotFoundError:
        return None
    except _UNREADABLE as exc:
        logger.warning("The note about a moved checkout could not be read: {}", exc)
        return None


def _save(path: Path, work: _Work) -> None:
    fields: dict[str, object] = asdict(work)
    _write(path, json.dumps(fields))


def _write(path: Path, content: str) -> None:
    atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        path,
        content,
        tmp_path=path.with_suffix(".tmp"),
        prepare_write=lambda: path.parent.mkdir(parents=True, exist_ok=True),
    )


def begin_agent_work(root: Path, phase: str, role: str | None) -> None:
    try:
        before = _read(root / _WORK)
        if before is not None and before.phase == phase:
            return
        (root / _UNTOLD).unlink(missing_ok=True)
        continues = before is not None and role not in {None, _STARTS_A_ROUND}
        this_round = before.this_round if before is not None and continues else ()
        _save(
            root / _WORK,
            _Work(phase, reviews=role == _REVIEWS, earlier=this_round, this_round=this_round),
        )
    except OSError as exc:
        logger.warning("A move of this checkout will not be told to the agent: {}", exc)


def _with(moves: tuple[_Move, ...], move: _Move, changed_files: ChangedFiles) -> tuple[_Move, ...]:
    if not moves or moves[-1].new != move.old:
        return (*moves, move)
    first = moves[-1]
    files = changed_files(first.old, move.new)
    joined = replace(
        move,
        old=first.old,
        files=_FILES_UNKNOWN if files is None else files,
        times=first.times + 1,
    )
    return (*moves[:-1], joined)


def record_checkout_move(root: Path, old: str, new: str, changed_files: ChangedFiles) -> None:
    work = _read(root / _WORK)
    if work is None:
        return
    files = changed_files(old, new)
    move = _Move(old, new, time.strftime("%H:%M"), _FILES_UNKNOWN if files is None else files)
    untold = _read(root / _UNTOLD) or _Work(work.phase)
    try:
        _save(
            root / _WORK,
            replace(
                work,
                this_round=_with(work.this_round, move, changed_files),
                now=_with(work.now, move, changed_files),
            ),
        )
        _save(root / _UNTOLD, replace(untold, now=_with(untold.now, move, changed_files)))
    except OSError as exc:
        logger.warning("The move of this checkout could not be noted for the agent: {}", exc)


def take_untold_move(root: Path) -> str:
    taken = root / f"{_UNTOLD}.{uuid4().hex}"
    try:
        (root / _UNTOLD).rename(taken)
        untold = _read(taken)
        taken.unlink(missing_ok=True)
    except FileNotFoundError:
        return ""
    except OSError as exc:
        logger.warning("The note about a moved checkout could not be taken: {}", exc)
        return ""
    return "\n\n".join(untold.notices) if untold is not None else ""


def prompt_naming_the_move(root: Path, prompt_file: str) -> str:
    work = _read(root / _WORK)
    if work is None or not work.notices:
        return prompt_file
    try:
        prompt = (root / prompt_file).read_text(encoding="utf-8")
        _write(root / _PROMPT, "\n\n".join((prompt.rstrip(), *work.notices)) + "\n")
    except OSError as exc:
        logger.warning("The prompt could not name the move of this checkout: {}", exc)
        return prompt_file
    take_untold_move(root)
    return str(root / _PROMPT)
