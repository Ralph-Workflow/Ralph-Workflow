from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

GHERKIN_STEP = re.compile(
    r"^\s{2,}(?:Given|When|Then|And|But|\*)\s.*\s#\s(?!\S+\.feature:)\S+:\d+(?:\s+\d+\.\d+s)?\s*$"
)
_GHERKIN_HEADING = re.compile(
    r"^\s*(?:Scenario(?: Outline| Template)?|Example|Rule|Feature|Background): "
    r".*\s#\s\S+\.feature:\d+\s*$"
)
_PASSED_TEST = re.compile(
    r"^(?!.*\b(?:FAILED|ERROR)\b)(?:"
    r"\S+::\S.*\sPASSED(?:\s+\[\s*\d+%\])?"
    r"|(?:\[gw\d+\]\s+(?:\[\s*\d+%\]\s+)?)?PASSED\s+\S+::\S.*"
    r"|\w+ \([\w.]+\) \.\.\. ok)\s*$"
)
_EXCEPTION_BELOW = re.compile(
    r":\d+:in [`']|\((?:\w+::)*\w*(?:Error|Exception)\)\s*$|^\s*Assertion Failed:"
)
_STOPPED_BY_A_SIGNAL = "(SignalException)"


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip())


def _is_below(line: str, step: str) -> bool:
    return bool(line.strip()) and indent_of(line) > indent_of(step)


def _lines_below(lines: Sequence[str], at: int) -> list[str]:
    end = at + 1
    while end < len(lines) and _is_below(lines[end], lines[at]):
        end += 1
    return list(lines[at + 1 : end])


def lists_a_name(line: str, following: str) -> bool:
    if GHERKIN_STEP.match(line):
        return not _is_below(following, line)
    return any(form.match(line) for form in (_GHERKIN_HEADING, _PASSED_TEST))


def shows_an_exception_below_a_step(lines: Sequence[str]) -> bool:
    for at, line in enumerate(lines[:-1]):
        if " # " not in line or not _is_below(lines[at + 1], line):
            continue
        if not GHERKIN_STEP.match(line):
            continue
        below = _lines_below(lines, at)
        stopped = any(_STOPPED_BY_A_SIGNAL in text for text in below)
        if not stopped and any(map(_EXCEPTION_BELOW.search, below)):
            return True
    return False


__all__ = [
    "GHERKIN_STEP",
    "indent_of",
    "lists_a_name",
    "shows_an_exception_below_a_step",
]
