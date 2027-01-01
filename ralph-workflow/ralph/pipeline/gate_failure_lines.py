from __future__ import annotations

import re
from typing import Final

from ralph.failure_digest import (
    FAILURE_WORDS,
    LinePattern,
    failure_excerpt,
    failure_line_digest,
    without_passing_reports,
)

FAILED_STEP_MARKERS = (
    re.compile(r"^[^\S\n]*\[verify\]\s+FAILED:\s*(.+?)\s*$", re.MULTILINE),
    re.compile(r"^FAILED[^\S\n]+([^\s(]\S*)", re.MULTILINE),
    re.compile(r"failed while running:\s*(.+?)\s*$", re.MULTILINE),
    re.compile(r"^[^\S\n]*[❌✗✘✖✕\u00d7]\s+(.+?) failed (?:in|after) \d", re.MULTILINE),
)
_FAILED_COMMAND_MARKERS = (
    re.compile(r"\bscript \"([^\"\n]+)\" exited with code (?!124\b)[1-9]\d*"),
    re.compile(
        r"\bCommand failed with exit (?!124\b)[1-9]\d*: (.+?)(?: \(\w+\))?\s*$", re.MULTILINE
    ),
    re.compile(r"\*\*\* \[(?:[^\]\n]*: )?([^\]\n]+)\] Error (?!124\b)[1-9]\d*"),
)
_SHOWN_FAILED_STEPS: Final[int] = 10
CANCELLED_MARKER = re.compile(r"^[^\S\n]*\[verify\]\s+CANCELLED\b", re.MULTILINE)
TIME_BUDGET_MARKERS: Final[tuple[str, ...]] = (
    "[DEADLINE REACHED]",
    "deadline exceeded",
    "budget exhausted",
    "deadline exhausted",
    "duration guard failed",
)
_MEASURED_OVER_LIMIT = r"measured \d+(?:\.\d+)?\s*ms at or above \d+(?:\.\d+)?\s*ms"
TIME_BUDGET_MARKER = re.compile(
    "|".join((*(re.escape(marker) for marker in TIME_BUDGET_MARKERS), _MEASURED_OVER_LIMIT)),
    re.IGNORECASE,
)
CORRECTNESS_FAILURE = re.compile(
    "|".join(
        (
            r"^\s*\[verify\]\s+FAILED:",
            r"^\s*(?:--- )?FAIL(?:ED)?\b",
            r"^\s*ERROR\b",
            r"failed while running:",
            r"\b[1-9]\d* (?:failed|failures?|errors?|offenses?)\b",
            r":\d+(?::\d+)?: error\b",
            r"\berror TS\d+",
            r"\bfailed with exit (?:code |status )?[1-9]\d*",
        )
    ),
    re.IGNORECASE,
)
_DIGEST_HALF_LINES: Final[int] = 100
_DIGEST_HALF_CHARS: Final[int] = 10000
_DIGEST_LINE_CHARS: Final[int] = 400
_DIGEST_LINE = re.compile(
    "|".join(
        (
            CORRECTNESS_FAILURE.pattern,
            TIME_BUDGET_MARKER.pattern,
            CANCELLED_MARKER.pattern,
            r"\b\w*(?:Error|Exception):",
            r"^\s*(?:fatal|panic)\b.*:",
            r"\bexited with (?:code |status )?[1-9]\d*\b",
            r"^\s*[❌✗✘✖✕\u00d7]\s+\S",
            r"\bfailed (?:in|after) \d",
            r"^\s*timeout:",
            r"\btimed out after \d",
            r"\bexceeded (?:its |the )?\d+(?:\.\d+)? ?(?:ms|s|m|h|sec|min|hour)\w*"
            r" (?:time )?(?:limit|timeout|budget)\b",
            r"^\s*\S*make(?:\[\d+\])?: \*\*\* .*\bError \d+",
        )
    ),
    re.IGNORECASE | re.MULTILINE,
)
_DIGEST_LINES: Final[LinePattern] = LinePattern(
    _DIGEST_LINE,
    (
        *("fail", "error", "exception", "offense", "fatal", "panic", "cancelled", "exited with"),
        *("timeout", "timed out", "exceeded", "deadline", "budget exhausted", "measured"),
        *"\u274c\u2717\u2718\u2716\u2715\u00d7",
    ),
)
_FAILED_STEP_LINES: Final[LinePattern] = LinePattern(
    re.compile("|".join(m.pattern for m in (*FAILED_STEP_MARKERS, *_FAILED_COMMAND_MARKERS))),
    ("fail", "exited with code", "error"),
)


def failed_steps(output: str) -> list[str]:
    report = "\n".join(without_passing_reports(output))
    found = [
        (match.start(), match.expand(r"\1").strip())
        for marker in (*FAILED_STEP_MARKERS, *_FAILED_COMMAND_MARKERS)
        for match in marker.finditer(report)
    ]
    steps: list[str] = []
    for _start, step in sorted(found):
        if step not in steps:
            steps.append(step)
    return steps[:_SHOWN_FAILED_STEPS]


def _digest_of_lines(report: list[str], pattern: LinePattern) -> str:
    return failure_line_digest(
        report,
        pattern,
        half_lines=_DIGEST_HALF_LINES,
        half_chars=_DIGEST_HALF_CHARS,
        line_chars=_DIGEST_LINE_CHARS,
    )


def digest_of_failures(report: list[str]) -> str:
    return _digest_of_lines(report, _DIGEST_LINES) or _digest_of_lines(report, FAILURE_WORDS)


def excerpt_of_failures(report: list[str]) -> str:
    return failure_excerpt(report, (_FAILED_STEP_LINES, _DIGEST_LINES, FAILURE_WORDS))


def shows_correctness_failure(output: str) -> bool:
    return any(
        CORRECTNESS_FAILURE.search(line) and not TIME_BUDGET_MARKER.search(line)
        for line in without_passing_reports(output)
    )


def may_show_a_failure(report: list[str]) -> bool:
    return any(
        (_DIGEST_LINES.finds(line) or FAILURE_WORDS.finds(line))
        and not CANCELLED_MARKER.search(line)
        for line in report
    )


_SHELL_DIAGNOSTIC = re.compile(r"^(?:/bin/)?sh: .*(?:syntax error|not found|unexpected)", re.I)
_INVOCATION_EXIT_CODES = frozenset({2, 127})


def why_it_never_started(exit_code: int, output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if (
        exit_code in _INVOCATION_EXIT_CODES
        and lines
        and all(_SHELL_DIAGNOSTIC.search(line) for line in lines)
    ):
        return f"the gate command never started (exit {exit_code}): {lines[-1]}"
    return ""


__all__ = [
    "CANCELLED_MARKER",
    "CORRECTNESS_FAILURE",
    "FAILED_STEP_MARKERS",
    "TIME_BUDGET_MARKER",
    "TIME_BUDGET_MARKERS",
    "digest_of_failures",
    "excerpt_of_failures",
    "failed_steps",
    "may_show_a_failure",
    "shows_correctness_failure",
    "why_it_never_started",
]
