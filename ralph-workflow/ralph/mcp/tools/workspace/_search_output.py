from __future__ import annotations

import os
import re
from typing import IO, TYPE_CHECKING, Final

from ralph.mcp.tools.workspace._found_line import FoundLine
from ralph.mcp.tools.workspace._unsearched import Unsearched

if TYPE_CHECKING:
    from collections.abc import Iterator

type SearchResult = FoundLine | Unsearched

_MAX_PART_BYTES: Final[int] = 65_536
_KEPT_BYTES: Final[int] = 4_000
_KEPT_BYTES_BEFORE_MATCH: Final[int] = 1_000
_BINARY_REASON: Final[str] = "it has a NUL byte, so matches near or after that byte are not shown"
_RG_LINE: Final[re.Pattern[bytes]] = re.compile(
    rb"(?P<path>[^\0]+)\0(?P<number>\d+)(?::(?P<column>\d+):|-)(?P<text>.*)", re.DOTALL
)
_BINARY_NOTICE: Final[re.Pattern[bytes]] = re.compile(
    rb"(?P<path>.+): (?:WARNING: stopped searching binary file after match|binary file matches)"
    rb"(?: \(found .*)?"
)


def read_results(output: IO[bytes]) -> Iterator[SearchResult]:
    while part := output.readline(_MAX_PART_BYTES):
        if len(part) < _MAX_PART_BYTES or part.endswith(b"\n"):
            result = _parse_line(part)
        else:
            result = _parse_long_line(output, part)
        if result is not None:
            yield result


def _parse_line(raw_line: bytes) -> SearchResult | None:
    line = raw_line.rstrip(b"\r\n")
    parsed = _RG_LINE.fullmatch(line)
    if parsed is None:
        notice = _BINARY_NOTICE.fullmatch(line)
        if notice is None:
            return None
        return Unsearched(_shown_path(notice["path"]), _BINARY_REASON)
    column: bytes | None = parsed["column"]
    text: bytes = parsed["text"]
    return FoundLine(
        path=_shown_path(parsed["path"]),
        number=int(parsed["number"]),
        text=_decode(text),
        match_start=len(_decode(text[: int(column) - 1])) if column is not None else None,
    )


def _parse_long_line(output: IO[bytes], part: bytes) -> FoundLine | None:
    parsed = _RG_LINE.fullmatch(part)
    column: bytes | None = parsed["column"] if parsed is not None else None
    match_offset = int(column) - 1 if column is not None else 0
    first = max(0, match_offset - _KEPT_BYTES_BEFORE_MATCH)
    last = first + _KEPT_BYTES
    text: bytes = parsed["text"] if parsed is not None else b""
    kept = text[first:last]
    size = len(text)
    while not part.endswith(b"\n") and (part := output.readline(_MAX_PART_BYTES)):
        text = part.rstrip(b"\r\n") if part.endswith(b"\n") else part
        kept += text[max(0, first - size) : max(0, last - size)]
        size += len(text)
    if parsed is None:
        return None
    return FoundLine(
        path=_shown_path(parsed["path"]),
        number=int(parsed["number"]),
        text=_decode(kept),
        match_start=len(_decode(kept[: match_offset - first])) if column is not None else None,
        cut=f"line has {size} bytes"
        + (f", the match starts at byte {match_offset + 1}" if column is not None else ""),
    )


def _shown_path(location: bytes) -> str:
    return os.fsdecode(location).removeprefix("./")


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


__all__ = ["SearchResult", "read_results"]
