from __future__ import annotations

import re
from itertools import pairwise
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.pipeline.gate_listed_names import GHERKIN_STEP
from ralph.pipeline.gate_time_limit import ends_a_step, group_at_its_limit

if TYPE_CHECKING:
    from collections.abc import Sequence

STOP_SIGNAL: Final = re.compile(r"^\s*SIG(?:TERM|KILL) \(SignalException\)\s*$")
_SCENARIO: Final = re.compile(
    r"^\s*(?:Scenario(?: Outline| Template)?|Example): .*\s#\s\S+\.feature:\d+\s*$"
)
_LISTING: Final = re.compile(
    r"^\s*(?:(?:Feature|Rule|Background): .*|@\S+(?:\s+@\S+)*|\|.*\||Using the \S+ profile\.{3})?"
    r"\s*$"
)
_SERVER_START: Final = re.compile(
    r"^(?:Capybara starting Puma\.\.\.|\* (?:Version|Min threads:|Listening on) .*)$"
)
_THIS_MACHINE = r"(?:127\.\d+\.\d+\.\d+|localhost|\[?::1\]?)"
_LOST: Final = (
    r"Connection (?:refused|reset by peer) - connect\(2\) for "
    rf'"{_THIS_MACHINE}" port \d+'
)
_LOST_CONNECTION: Final = re.compile(
    rf"^\s+(?:Failed to open TCP connection(?: to {_THIS_MACHINE}:\d+)? \({_LOST}\)|{_LOST}) "
    r"\(Errno::(?:ECONNREFUSED|ECONNRESET)\)\s*$"
)
_BACKTRACE: Final = re.compile(r"^\s+\S*/\S+:\d+:in [`'].*$")
_IN_BRACKETS: Final = re.compile(r"\(([^()]+)\)$")
_BEFORE_A_NAME: Final = re.compile(r"^\W+")


class WithoutStoppedLanes(NamedTuple):
    lines: list[str]
    stopped: int


class _Lane(NamedTuple):
    start: int
    end: int
    at_its_limit: bool


def _names_at_their_limit(block: Sequence[str]) -> list[str]:
    groups = [group[0] for group in map(group_at_its_limit, block) if group is not None]
    return [
        bracket.expand(r"\1") if (bracket := _IN_BRACKETS.search(name)) else name
        for name in sorted(set(groups))
    ]


def _lanes(block: Sequence[str]) -> list[_Lane]:
    endings: dict[int, bool] = {}
    starts: set[str] = set()
    for name in _names_at_their_limit(block):
        word = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])")
        found = [
            (at, match.start())
            for at, line in enumerate(block)
            if not line[:1].isspace()
            and (match := word.search(line))
            and group_at_its_limit(line) is None
        ]
        if len(found) != 1:
            return []
        for at, start in found:
            endings[at] = True
            starts.add(block[at][:start])
    for at, line in enumerate(block):
        if any(start.strip() and line.startswith(start) for start in starts):
            endings.setdefault(at, False)
    ends = sorted(endings)
    lanes = [_Lane(before + 1, end, endings[end]) for before, end in pairwise([-1, *ends])]
    after = block[ends[-1] + 1 :] if ends else []
    each_has_its_own = all(
        any(map(_SCENARIO.match, block[lane.start : lane.end])) for lane in lanes
    )
    return lanes if each_has_its_own and not any(map(_SCENARIO.match, after)) else []


def _follows_from_the_stop(output: Sequence[str], step: str) -> list[int]:
    stop = next((at for at, line in enumerate(output) if STOP_SIGNAL.match(line)), None)
    if stop is None:
        return []
    excused = [stop]
    for at, line in enumerate(output):
        if at == stop or _is_listed(line, step):
            continue
        if at < stop or not (_LOST_CONNECTION.match(line) or _BACKTRACE.match(line)):
            return []
        excused.append(at)
    return excused


def _is_listed(line: str, step: str) -> bool:
    return (
        any(form.match(line) for form in (GHERKIN_STEP, _SCENARIO, _LISTING, _SERVER_START))
        or group_at_its_limit(line) is not None
        or line.strip() == step
    )


def without_what_follows_from_a_stopped_lane(lines: Sequence[str]) -> WithoutStoppedLanes:
    kept, stopped, start = list(lines), 0, 0
    if not any(map(STOP_SIGNAL.match, lines)):
        return WithoutStoppedLanes(kept, stopped)
    for end, line in enumerate(lines):
        step, failed, _ = _BEFORE_A_NAME.sub("", line).partition(" failed ")
        if not step[:1].isalpha() or not ends_a_step(line):
            continue
        block = lines[start:end] if failed else []
        for lane in _lanes(block):
            output = block[lane.start : lane.end]
            excused = _follows_from_the_stop(output, step) if lane.at_its_limit else []
            for at in excused:
                kept[start + lane.start + at] = ""
            stopped += bool(excused)
        start = end + 1
    return WithoutStoppedLanes(kept, stopped)


__all__ = ["STOP_SIGNAL", "WithoutStoppedLanes", "without_what_follows_from_a_stopped_lane"]
