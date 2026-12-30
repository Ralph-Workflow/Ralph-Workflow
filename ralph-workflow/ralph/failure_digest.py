from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

_EXCERPT_LINES_BEFORE: Final[int] = 25
_EXCERPT_LINES_AFTER: Final[int] = 3
_EXCERPT_BLOCKS: Final[int] = 4
_EXCERPT_BLOCK_CHARS: Final[int] = 2500
_EXCERPT_LINE_CHARS: Final[int] = 400

_PASSING_REPORT = re.compile(
    r"^\s*(?:(?:--- )?PASS(?:ED)?\b|ok\b|[✓✔✅]|\[PASS\])"
    r"|(?:\.\.\.|…)\s*ok\s*$"
    r"|::\S.*\sPASSED(?:\s+\[\s*\d+%\])?\s*$",
    re.IGNORECASE,
)


def without_passing_reports(output: str) -> str:
    return "\n".join(line for line in output.splitlines() if not _PASSING_REPORT.search(line))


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
    output: str,
    pattern: re.Pattern[str],
    *,
    half_lines: int,
    half_chars: int,
    line_chars: int,
) -> str:
    lines = [line.strip()[:line_chars] for line in output.splitlines() if pattern.search(line)]
    head = _leading_lines(lines, max_lines=half_lines, max_chars=half_chars)
    tail = _leading_lines(lines[len(head) :][::-1], max_lines=half_lines, max_chars=half_chars)[
        ::-1
    ]
    omitted = len(lines) - len(head) - len(tail)
    gap = [f"... {omitted} more matching lines ..."] if omitted else []
    return "\n".join((*head, *gap, *tail))


def failure_excerpt(output: str, patterns: Sequence[re.Pattern[str]]) -> str:
    lines = [line.rstrip()[:_EXCERPT_LINE_CHARS] for line in output.splitlines() if line.strip()]
    for pattern in patterns:
        blocks = _blocks_around(lines, pattern)
        if blocks:
            return "\n...\n".join(blocks)
    return ""


def _blocks_around(lines: list[str], pattern: re.Pattern[str]) -> list[str]:
    blocks: list[str] = []
    end = 0
    for index, line in enumerate(lines):
        if len(blocks) == _EXCERPT_BLOCKS:
            break
        if index < end or not pattern.search(line):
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


__all__ = ["failure_excerpt", "failure_line_digest", "without_passing_reports"]
