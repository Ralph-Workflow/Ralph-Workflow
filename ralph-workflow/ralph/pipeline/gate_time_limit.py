from __future__ import annotations

import heapq
import math
import re
import signal
from itertools import chain, zip_longest
from operator import itemgetter
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.failure_digest import FAILURE_WORDS
from ralph.pipeline.gate_failure_lines import CORRECTNESS_FAILURE, TIME_BUDGET_MARKER
from ralph.pipeline.gate_listed_names import lists_a_name, shows_an_exception_below_a_step
from ralph.pipeline.gate_wrapper_exits import without_wrapper_exits_at_a_limit

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

_SHOWN_SLOW_STEPS: Final[int] = 5
_MOST_STEPS_KEPT: Final[int] = 60
_SIGNALS_FROM_OUTSIDE: Final[frozenset[int]] = frozenset(
    {signal.SIGHUP, signal.SIGINT, signal.SIGKILL, signal.SIGTERM}
)
_STEP_NAME_CHARS: Final[int] = 80
_SHARE_OF_THE_LIMIT: Final[float] = 0.95
_LONGEST_SHARE_OF_THE_LIMIT: Final[float] = 1.25
_TIME_TO_STOP_SECONDS: Final[float] = 5.0
_UNIT_SECONDS: Final[dict[str, float]] = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
_DURATION = r"(\d+(?:\.\d+)?)\s*(ms|milliseconds?|s|secs?|seconds?|m|mins?|minutes?|h|hours?)?\b"
_LIMIT = r"(?:time ?)?(?:limit|time-?out|budget|deadline)"
_LIMIT_REACHED: Final[tuple[re.Pattern[str], ...]] = tuple(
    re.compile(text, re.IGNORECASE)
    for text in (
        rf"\bexceeded (?:its |the |a )?{_DURATION} {_LIMIT}\b",
        rf"\bexceeded (?:its |the |a )?{_LIMIT} of {_DURATION}",
        rf"\b{_LIMIT} of {_DURATION} (?:was |has been )?(?:exceeded|reached|hit)\b",
        rf"\btimed out after {_DURATION}",
    )
)
_LIMIT_EXCEEDED: Final[tuple[re.Pattern[str], ...]] = _LIMIT_REACHED[:2]
_GROUP_NAME = re.compile(r"^\s*(?:time-?out: )?(?P<name>[A-Za-z][^:]*?)\s*$", re.IGNORECASE)
_EXIT_OF_A_TIME_LIMIT = re.compile(
    r"\b(?:exit(?:ed|s)?(?: with)?(?: code| status)?|error)[ :=]+124\b", re.IGNORECASE
)
_STEP_RESULT = re.compile(
    r"^\W*(?P<name>\S.*?)\s+(?P<verdict>passed|succeeded|failed) (?:in|after) "
    rf"{_DURATION}",
    re.IGNORECASE,
)
_TELLS_A_RESULT = re.compile(r"\s(?:passed|succeeded|failed) (?:in|after) \d", re.IGNORECASE)
_WHOLE_RUN = (
    r"(?:the )?(?:gate|ci|build|command|pipeline|run|verify|verification|checks?|script|job)"
)
_NAMES_THE_WHOLE_RUN = re.compile(rf"^{_WHOLE_RUN}$", re.IGNORECASE)
_CLOSING_LINE = re.compile(
    rf"^\W*(?:(?:failed|failure|error): )?{_WHOLE_RUN} "
    r"(?:failed|exited|ended|finished)(?: with)?(?: exit)?(?: code| status)?"
    r"(?: \d+)?(?:$|[.;:,])",
    re.IGNORECASE,
)
_FAILURE_MARK = re.compile(r"^\s*[❌✗✘✖✕\u00d7]\s*\S")
_PROGRESS_ROW = re.compile(r"^[.*sSxXFE]{3,}(?=$|\s|\[|TIMEOUT)")
_SAYS_SOMETHING: Final[tuple[str, ...]] = (
    *("passed", "succeeded", "fail", "error", "exception", "offense", "violation", "aborted"),
    *("exceeded", "limit", "timed out", "timeout", "budget", "deadline", "124", "measured"),
    *("exited", "ended", "finished"),
    *"\u274c\u2717\u2718\u2716\u2715\u00d7",
)
_OTHER_FAILURE = re.compile(
    r"\bpanic(?:ked)?\b|^\s*not ok \d|\bsegmentation fault\b|\bcore dumped\b|\bcommand not found\b"
    r"|\bwould (?:be )?reformat(?:ted)?\b|\bundefined(?: reference|:)|\bnpm ERR!|\bdrift detected\b"
    r"|\berror(?:\[\w+\])?:|\bfound [1-9]\d* (?:errors?|vulnerabilit(?:y|ies))\b",
    re.IGNORECASE,
)
_CITED_OUTPUT_SECTION = re.compile(r"\S+\.md \u00a7 Failure output\b")
_LONGEST_LINE_CHARS: Final[int] = 1000
_MAKE_STOPPED = re.compile(
    r"^\s*\S*make(?:\[\d+\])?: \*\*\* (?!Waiting for unfinished jobs)"
    r"(?!.*(?:\bError 124|\] (?:Terminated|Killed|Interrupt|Hangup))\b)"
)
_PLAIN_MAKE_COMMAND = re.compile(
    r"^\s*make[ \t]+(?:(?:-C[ \t]*|--directory[= \t][ \t]*)(?![-=])[\w./~+@%:,-]+[ \t]+)?"
    r"(?P<target>[A-Za-z_][\w.-]*)\s*$"
)
_RAISED = re.compile(r"\b(?!Timeout)\w*(?:Error|Exception):")


def _seconds(number: str, unit: str) -> float:
    folded = unit.casefold()
    key = "ms" if folded.startswith(("ms", "milli")) else folded[:1] or "s"
    return float(number) * _UNIT_SECONDS[key]


class _StepResult(NamedTuple):
    name: str
    failed: bool
    seconds: float

    @property
    def is_the_whole_run(self) -> bool:
        return _NAMES_THE_WHOLE_RUN.match(self.name) is not None


def _step_result(line: str) -> _StepResult | None:
    match = _STEP_RESULT.search(line) if _TELLS_A_RESULT.search(line) else None
    if match is None:
        return None
    failed = match.expand(r"\g<verdict>").casefold() == "failed"
    if not failed and CORRECTNESS_FAILURE.search(line):
        return None
    return _StepResult(
        match.expand(r"\g<name>"),
        failed,
        _seconds(match.expand(r"\3"), match.expand(r"\4")),
    )


def _reached_limit(line: str) -> float | None:
    for pattern in _LIMIT_REACHED:
        match = pattern.search(line)
        if match is not None:
            return _seconds(match.expand(r"\1"), match.expand(r"\2"))
    if TIME_BUDGET_MARKER.search(line):
        return math.inf
    return 0.0 if _EXIT_OF_A_TIME_LIMIT.search(line) else None


def group_at_its_limit(line: str) -> tuple[str, float] | None:
    for pattern in _LIMIT_EXCEEDED:
        match = pattern.search(line)
        named = _GROUP_NAME.match(line[: match.start()]) if match is not None else None
        if match is not None and named is not None:
            name = named.expand(r"\g<name>")[:_STEP_NAME_CHARS]
            return name, _seconds(match.expand(r"\1"), match.expand(r"\2"))
    return None


def ends_a_step(line: str) -> bool:
    step = _step_result(line)
    return step is not None and not step.is_the_whole_run


def _has_a_failed_test_in_its_progress(line: str) -> bool:
    row = _PROGRESS_ROW.match(line)
    return row is not None and "." in row[0] and any(mark in row[0] for mark in "FE")


def _says_something(line: str) -> bool:
    folded = line.casefold()
    for text in _SAYS_SOMETHING:
        if text in folded:
            return True
    return _OTHER_FAILURE.search(line) is not None


def _telling_lines(lines: Sequence[str], then: str = "") -> Iterator[str]:
    half = _LONGEST_LINE_CHARS // 2
    for line, following in zip_longest(lines, lines[1:], fillvalue=then):
        shown = line if len(line) <= 2 * half else f"{line[:half]} {line[-half:]}"
        if _says_something(shown) and not lists_a_name(shown, following):
            yield shown


def telling_lines(lines: Sequence[str]) -> list[str]:
    return list(_telling_lines(lines))


def _shows_a_failed_test(line: str) -> bool:
    if _EXIT_OF_A_TIME_LIMIT.search(line):
        return False
    return CORRECTNESS_FAILURE.search(line) is not None or _FAILURE_MARK.search(line) is not None


def _ended_at(limit: float, seconds: float) -> bool:
    if limit in (0.0, math.inf):
        return seconds >= limit
    longest = limit * _LONGEST_SHARE_OF_THE_LIMIT + _TIME_TO_STOP_SECONDS
    return limit * _SHARE_OF_THE_LIMIT <= seconds <= longest


def _more_follows_the_last_limit(lines: Sequence[str]) -> bool:
    for line, following in zip(reversed(lines), chain(("",), reversed(lines)), strict=False):
        if _reached_limit(line) is not None and not lists_a_name(line, following):
            return False
        if line.strip() and not _CLOSING_LINE.search(line):
            return True
    return False


def _closing_line_of(command: str) -> re.Pattern[str] | None:
    plain = _PLAIN_MAKE_COMMAND.match(command)
    if plain is None:
        return None
    target = re.escape(plain.expand(r"\g<target>"))
    return re.compile(rf"^make: \*\*\* \[(?:[^\]\s]+:\d+: )?{target}\] Error [12]\s*$")


def _a_passed_step_hides_a_failure(told: Iterable[str]) -> bool:
    doubtful = False
    for line in told:
        step = _step_result(line)
        if step is None:
            doubtful = doubtful or any(
                (_RAISED.search(line), _OTHER_FAILURE.search(line), FAILURE_WORDS.finds(line))
            )
        elif not step.is_the_whole_run:
            if doubtful and not step.failed:
                return True
            doubtful = False
    return False


def _name_and_failure(line: str) -> tuple[str, bool] | None:
    step = _step_result(line)
    return None if step is None or not step.name[0].isalpha() else (step.name, step.failed)


def failed_on_time_only(lines: Sequence[str], *, stopped_by_limit: bool, command: str = "") -> bool:
    lines = without_wrapper_exits_at_a_limit(lines, _name_and_failure)
    closing = _closing_line_of(command)
    stops = [at for at, line in enumerate(lines) if "***" in line and _MAKE_STOPPED.match(line)]
    if not stops:
        return _only_time_failed(lines, _telling_lines(lines), stopped_by_limit=stopped_by_limit)
    if closing is None or len(stops) > 1 or not closing.match(lines[stops[0]]):
        return False
    before, after = lines[: stops[0]], lines[stops[0] + 1 :]
    if not any(step.failed for step in _last_results(_telling_lines(before)).values()):
        return False
    told = [*_telling_lines(before, after[0] if after else ""), *_telling_lines(after)]
    return not _a_passed_step_hides_a_failure(told) and _only_time_failed(
        [*before, *after], told, stopped_by_limit=stopped_by_limit
    )


def _only_time_failed(lines: Sequence[str], told: Iterable[str], *, stopped_by_limit: bool) -> bool:
    limit: float | None = None
    failed_on_time = False
    unexplained = False
    doubtful = False
    failed_tests = any(map(_has_a_failed_test_in_its_progress, lines))
    if failed_tests or shows_an_exception_below_a_step(lines):
        return False
    for line in told:
        step = _step_result(line)
        if step is not None and not step.is_the_whole_run:
            if step.failed:
                if limit is None or unexplained or not _ended_at(limit, step.seconds):
                    return False
                failed_on_time = True
            limit, unexplained, doubtful = None, False, False
            continue
        if step is not None and not step.failed:
            continue
        if step is not None or _CLOSING_LINE.search(line):
            if limit is None and not failed_on_time:
                return False
            continue
        if _shows_a_failed_test(line):
            return False
        reached = _reached_limit(line)
        if reached is not None:
            limit = reached
        elif _RAISED.search(line) or _OTHER_FAILURE.search(line):
            unexplained = True
        elif FAILURE_WORDS.finds(line if limit is None else _CITED_OUTPUT_SECTION.sub("", line)):
            unexplained = unexplained or limit is None
            doubtful = True
    if unexplained or (doubtful and not failed_on_time):
        return False
    ends_at_a_limit = limit not in (None, math.inf) and not _more_follows_the_last_limit(lines)
    return failed_on_time or stopped_by_limit or ends_at_a_limit


def _seconds_by_step(lines: Sequence[str]) -> dict[str, float]:
    seconds: dict[str, float] = {}
    for line in _telling_lines(lines):
        step = _step_result(line)
        if step is None or step.is_the_whole_run or not any(map(str.isalpha, step.name)):
            continue
        name = step.name[:_STEP_NAME_CHARS]
        seconds[name] = max(seconds.get(name, 0.0), step.seconds)
    return seconds


def reported_steps(lines: Sequence[str]) -> tuple[str, ...]:
    return tuple(name for name in _seconds_by_step(lines) if not name[0].isdigit())


def limit_that_ended(lines: Sequence[str], elapsed_seconds: float) -> float:
    ends = [elapsed_seconds]
    limits: list[float] = []
    for line in _telling_lines(lines):
        step = _step_result(line)
        limit = _reached_limit(line)
        if step is not None and step.failed:
            ends.append(step.seconds)
        elif limit is not None and 0 < limit < math.inf:
            limits.append(limit)
    return next(
        (limit for limit in reversed(limits) if any(_ended_at(limit, end) for end in ends)), 0.0
    )


def slowest_steps(lines: Sequence[str]) -> list[str]:
    seconds = _seconds_by_step(lines)
    slowest = heapq.nlargest(_SHOWN_SLOW_STEPS, seconds.items(), key=itemgetter(1))
    return [f"{name} ({took:.0f} s)" for name, took in slowest]


def _last_results(told: Iterable[str]) -> dict[str, _StepResult]:
    return {
        step.name[:_STEP_NAME_CHARS]: step
        for step in map(_step_result, told)
        if step is not None and step.name[0].isalpha() and not step.is_the_whole_run
    }


def steps_that_passed(lines: Sequence[str]) -> list[str]:
    return [name for name, step in _last_results(_telling_lines(lines)).items() if not step.failed]


def steps_that_failed(lines: Sequence[str]) -> list[str]:
    return [
        f"{name} ({step.seconds:.0f} s)"
        for name, step in _last_results(_telling_lines(lines)).items()
        if step.failed
    ]


def comparable_steps(lines: Sequence[str]) -> tuple[str, ...]:
    steps = reported_steps(lines)
    return steps if len(steps) <= _MOST_STEPS_KEPT else ()


def unreported_steps(expected: Sequence[str], reported: Sequence[str]) -> tuple[str, ...]:
    if not set(reported) <= set(expected):
        return ()
    return tuple(step for step in expected if step not in reported)


def stopped_from_outside(exit_code: int) -> bool:
    return -exit_code in _SIGNALS_FROM_OUTSIDE


__all__ = [
    "comparable_steps",
    "ends_a_step",
    "failed_on_time_only",
    "group_at_its_limit",
    "limit_that_ended",
    "reported_steps",
    "slowest_steps",
    "steps_that_failed",
    "steps_that_passed",
    "stopped_from_outside",
    "telling_lines",
    "unreported_steps",
]
