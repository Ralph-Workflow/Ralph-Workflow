from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

_EXCERPT_LINES_BEFORE: Final[int] = 25
_EXCERPT_LINES_AFTER: Final[int] = 3
_EXCERPT_BLOCKS: Final[int] = 4
_EXCERPT_BLOCK_CHARS: Final[int] = 2500
_EXCERPT_LINE_CHARS: Final[int] = 400


@dataclass(frozen=True)
class LinePattern:
    pattern: re.Pattern[str]
    needs_one_of: tuple[str, ...]

    def finds(self, line: str) -> bool:
        folded = line.casefold()
        for text in self.needs_one_of:
            if text in folded:
                return self.pattern.search(line) is not None
        return False


_PASSING_REPORT = LinePattern(
    re.compile(
        r"^\s*(?:(?:--- )?PASS(?:ED)?\b|ok\b|[✓✔✅]|\[PASS\])"
        r"|(?:\.\.\.|…)\s*ok\s*$"
        r"|::\S.*\sPASSED(?:\s+\[\s*\d+%\])?\s*$",
        re.IGNORECASE,
    ),
    ("pass", "ok", "✓", "✔", "✅"),
)


FAILURE_WORDS: Final[LinePattern] = LinePattern(
    re.compile(
        r"(?<![\w-])(?<!\b0 )(?<!\bno )(?<!\bwithout )"
        r"(?:failed|failures?|failing|errors?|violations?|aborted)(?![\w-])",
        re.IGNORECASE,
    ),
    ("fail", "error", "violation", "aborted"),
)


def without_passing_reports(output: str) -> list[str]:
    return [line for line in output.splitlines() if not _PASSING_REPORT.finds(line)]


def _leading_lines(lines: list[str], *, max_lines: int, max_chars: int) -> list[str]:
    kept: list[str] = []
    size = 0
    for line in lines[:max_lines]:
        size += len(line) + 1
        if size > max_chars:
            break
        kept.append(line)
    return kept


def failure_line_digest(
    report: Iterable[str],
    pattern: LinePattern,
    *,
    half_lines: int,
    half_chars: int,
    line_chars: int,
) -> str:
    lines = [line.strip()[:line_chars] for line in report if pattern.finds(line)]
    head = _leading_lines(lines, max_lines=half_lines, max_chars=half_chars)
    tail = _leading_lines(lines[len(head) :][::-1], max_lines=half_lines, max_chars=half_chars)[
        ::-1
    ]
    omitted = len(lines) - len(head) - len(tail)
    gap = [f"... {omitted} more matching lines ..."] if omitted else []
    return "\n".join((*head, *gap, *tail))


def failure_excerpt(report: Iterable[str], patterns: Sequence[LinePattern]) -> str:
    lines = [line.rstrip()[:_EXCERPT_LINE_CHARS] for line in report if line.strip()]
    for pattern in patterns:
        blocks = _blocks_around(lines, pattern)
        if blocks:
            return "\n...\n".join(blocks)
    return ""


def _blocks_around(lines: list[str], pattern: LinePattern) -> list[str]:
    blocks: list[str] = []
    end = 0
    for index, line in enumerate(lines):
        if len(blocks) == _EXCERPT_BLOCKS:
            break
        if index < end or not pattern.finds(line):
            continue
        start = max(end, index - _EXCERPT_LINES_BEFORE)
        end = index + _EXCERPT_LINES_AFTER + 1
        closing = lines[index:end]
        room = _EXCERPT_BLOCK_CHARS - sum(len(kept) + 1 for kept in closing)
        leading = _leading_lines(
            lines[start:index][::-1], max_lines=_EXCERPT_LINES_BEFORE, max_chars=max(0, room)
        )
        blocks.append("\n".join((*leading[::-1], *closing)))
    return blocks


__all__ = [
    "FAILURE_WORDS",
    "LinePattern",
    "failure_excerpt",
    "failure_line_digest",
    "without_passing_reports",
]
