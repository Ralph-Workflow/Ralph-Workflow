from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.pipeline.gate_listed_names import GHERKIN_STEP, indent_of
from ralph.pipeline.gate_stopped_lanes import (
    STOP_SIGNAL,
    without_what_follows_from_a_stopped_lane,
)
from ralph.pipeline.gate_time_limit import ends_a_step, group_at_its_limit

if TYPE_CHECKING:
    from collections.abc import Sequence

_SIGNAL_MARK: Final[str] = "(SignalException)"
_SCENARIO = re.compile(
    r"^\s*(?:Scenario(?: Outline| Template)?|Example): .*\s#\s(?P<place>\S+\.feature:\d+)\s*$"
)
_LIST_OF_FAILURES: Final[str] = "Failing Scenarios:"
_LISTED_FAILURE = re.compile(r"^cucumber (?P<place>\S+\.feature:\d+) # (?:Scenario|Example): ")
_COUNT = re.compile(
    r"^\d+ (?P<what>scenario|step)s? \((?P<failed>\d+) failed(?:, \d+ (?:skipped|passed))*\)\s*$"
)


class LinesWithoutKilled(NamedTuple):
    lines: list[str]
    killed: int


def _end_of_block(lines: Sequence[str], heading: int) -> int:
    end = heading + 1
    while end < len(lines) and lines[end].strip():
        if indent_of(lines[end]) <= indent_of(lines[heading]):
            break
        end += 1
    return end


def _lines_of_the_stop(lines: Sequence[str], heading: int, end: int) -> list[int]:
    extra = [
        at
        for at in range(heading + 1, end)
        if not GHERKIN_STEP.match(lines[at]) and not lines[at].lstrip().startswith("|")
    ]
    return extra if extra and STOP_SIGNAL.match(lines[extra[0]]) else []


class _Lane:
    def __init__(self) -> None:
        self.seen: tuple[str, ...] = ()
        self.killed: tuple[str, ...] = ()
        self.explained: tuple[int, ...] = ()
        self.listed = False
        self.scenarios_counted = False

    def adds_scenario(self, place: str, stop: Sequence[int]) -> None:
        self.seen += (place,)
        if stop:
            self.killed += (place,)
            self.explained += tuple(stop)

    def confirms_list(self, lines: Sequence[str], at: int) -> None:
        places: list[str] = []
        for line in lines[at + 1 :]:
            match = _LISTED_FAILURE.match(line)
            if match is None:
                break
            places.append(match.expand(r"\g<place>"))
        self.listed = (
            len(places) == len(self.killed)
            and all(self.seen.count(place) == 1 for place in self.killed)
            and all(
                any(f"/{listed}".endswith(f"/{place}") for listed in places)
                for place in self.killed
            )
        )
        self.explained += (at,)

    def confirms_count(self, at: int, count: re.Match[str]) -> bool:
        self.explained += (at,)
        matches = int(count.expand(r"\g<failed>")) == len(self.killed)
        if count.expand(r"\g<what>") == "scenario":
            self.scenarios_counted = matches
            return False
        return matches and self.scenarios_counted and self.listed


def without_killed_scenarios(lines: Sequence[str]) -> LinesWithoutKilled:
    kept, killed = list(lines), 0
    if not any(_SIGNAL_MARK in line for line in lines):
        return LinesWithoutKilled(kept, killed)
    lane, at = _Lane(), 0
    while at < len(lines):
        line = lines[at]
        count = _COUNT.match(line)
        scenario = _SCENARIO.match(line)
        if scenario is not None:
            end = _end_of_block(lines, at)
            lane.adds_scenario(scenario.expand(r"\g<place>"), _lines_of_the_stop(lines, at, end))
            at = end
            continue
        if line.strip() == _LIST_OF_FAILURES:
            lane.confirms_list(lines, at)
        elif count is not None:
            if lane.confirms_count(at, count) and lane.killed:
                killed += len(lane.killed)
                for explained in lane.explained:
                    kept[explained] = ""
            if count.expand(r"\g<what>") == "step":
                lane = _Lane()
        elif group_at_its_limit(line) is not None or ends_a_step(line):
            lane = _Lane()
        at += 1
    rest = without_what_follows_from_a_stopped_lane(kept)
    return LinesWithoutKilled(rest.lines, killed + rest.stopped)


def killed_scenarios_fact(count: int) -> str:
    if not count:
        return ""
    counted, was = ("1 scenario", "was") if count == 1 else (f"{count} scenarios", "were")
    return (
        f"{counted} counted as failed {was} ended by a stop signal while running. The signal is "
        "the first error in each, so errors after it there, and connections to this machine lost "
        "later in the same group, are taken for its consequence. Where a group printed no closing "
        "summary, it ended early, and what it had not run yet is unknown."
    )


__all__ = ["LinesWithoutKilled", "killed_scenarios_fact", "without_killed_scenarios"]
