from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ralph.checked_accessors import as_object_dict, loads_json

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

_STEP_START: Final = "step_start"
_STEP_FINISH: Final = "step_finish"
_CUT_OFF_REASON: Final = "length"
_GENERATED: Final = ("output", "reasoning")


@dataclass(frozen=True)
class AnswerCutOff:
    tokens: int = 0

    @property
    def text(self) -> str:
        after = f" after {self.tokens} tokens" if self.tokens else ""
        return f"the model's answer was cut off at its output limit{after}"


def cut_off_in_step(event: Mapping[str, object]) -> AnswerCutOff | None:
    if event.get("type") != _STEP_FINISH:
        return None
    part = _mapping(event.get("part"))
    if part.get("reason") != _CUT_OFF_REASON:
        return None
    counts = _mapping(part.get("tokens"))
    generated = [counts.get(name) for name in _GENERATED]
    return AnswerCutOff(sum(count for count in generated if isinstance(count, int)))


def last_answer_cut_off(raw_lines: Sequence[str]) -> AnswerCutOff | None:
    for line in reversed(raw_lines):
        try:
            event = as_object_dict(loads_json(line))
        except (ValueError, TypeError):
            continue
        if event.get("type") in {_STEP_START, _STEP_FINISH}:
            return cut_off_in_step(event)
    return None


def _mapping(value: object) -> Mapping[str, object]:
    try:
        return as_object_dict(value)
    except TypeError:
        return {}


__all__ = ["AnswerCutOff", "cut_off_in_step", "last_answer_cut_off"]
