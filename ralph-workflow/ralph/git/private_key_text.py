from __future__ import annotations

import re
from bisect import bisect_left
from typing import Final

REDACTED_PRIVATE_KEY: Final[str] = "[redacted: private key]"

_KIND: Final[str] = r"(?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
_BEGIN: Final[re.Pattern[str]] = re.compile(rf"-----BEGIN {_KIND}")
_END: Final[re.Pattern[str]] = re.compile(rf"-----END {_KIND}")
_HEADER: Final[re.Pattern[str]] = re.compile(r"\b(?:Proc-Type|DEK-Info): ")
_SAME_LINE_BODY: Final[re.Pattern[str]] = re.compile(
    r"(?:\\+[nr]|[\s\"'+,])*(?P<run>[A-Za-z0-9+/]{16,})"
)
_LINE_BODY: Final[re.Pattern[str]] = re.compile(
    r"(?<![A-Za-z0-9+/])(?P<run>[A-Za-z0-9+/]{16,}={0,2})[\"',\\\s]*$"
)
_NUMBER: Final[re.Pattern[str]] = re.compile(r"\d+")
_FULL_BODY_LINE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9+/]{60,}")
_LINES_BEFORE_THE_BODY: Final[int] = 5
_LONGEST_PREFIX: Final[int] = 400
_FREE_SLASHES: Final[int] = 2
_LETTERS_PER_SLASH: Final[int] = 8


def _looks_encoded(run: str) -> bool:
    return (
        run != run.lower()
        and run != run.upper()
        and any(char.isdigit() for char in run)
        and run.count("/") <= _FREE_SLASHES + len(run) // _LETTERS_PER_SLASH
    )


def _shape(prefix: str) -> str:
    return _NUMBER.sub("0", re.sub(r"\s+", " ", prefix))


def _is_body_line(line: str, begin_shape: str) -> bool:
    if _HEADER.search(line):
        return True
    if any(_looks_encoded(run[0]) for run in _FULL_BODY_LINE.finditer(line)):
        return True
    body = _LINE_BODY.search(line)
    if body is None or not _looks_encoded(body["run"]):
        return False
    return begin_shape.startswith(_shape(line[: body.start()]))


def _is_followed_by_a_key(content: str, begin: re.Match[str], next_begin: int) -> bool:
    line_start = content.rfind("\n", 0, begin.start()) + 1
    line_end = content.find("\n", begin.end())
    rest = content[begin.end() : min(next_begin, line_end if line_end >= 0 else len(content))]
    same_line = _SAME_LINE_BODY.match(rest)
    if _HEADER.search(rest) or (same_line is not None and _looks_encoded(same_line["run"])):
        return True
    begin_shape = _shape(content[line_start : min(begin.start(), line_start + _LONGEST_PREFIX)])
    for _ in range(_LINES_BEFORE_THE_BODY):
        if line_end < 0:
            return False
        start = line_end + 1
        line_end = content.find("\n", start)
        stop = line_end if line_end >= 0 else len(content)
        if stop > next_begin:
            return False
        if _is_body_line(content[start:stop], begin_shape):
            return True
    return False


def _key_end(content: str, begin: re.Match[str], ends: list[re.Match[str]], next_begin: int) -> int:
    index = bisect_left(ends, begin.end(), key=re.Match.start)
    end = ends[index] if index < len(ends) and ends[index].start() < next_begin else None
    if end is not None and "-" not in content[begin.end() : end.start()]:
        return end.end()
    if not _is_followed_by_a_key(content, begin, next_begin):
        return begin.end()
    return end.end() if end is not None else next_begin


def redact_private_keys(content: str) -> str:
    begins = list(_BEGIN.finditer(content))
    if not begins:
        return content
    ends = list(_END.finditer(content))
    kept: list[str] = []
    position = 0
    for begin, following in zip(begins, [*begins[1:], None], strict=True):
        next_begin = following.start() if following is not None else len(content)
        kept.extend((content[position : begin.start()], REDACTED_PRIVATE_KEY))
        position = _key_end(content, begin, ends, next_begin)
    kept.append(content[position:])
    return "".join(kept)


__all__ = ["REDACTED_PRIVATE_KEY", "redact_private_keys"]
