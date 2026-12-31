from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from ralph.mcp.tools.workspace._utils import _ReadSelector

_LIKELY_MEANT_AS_LINES: Final[int] = 1000


def reads_bytes(sel: _ReadSelector) -> bool:
    return _byte_offset(sel) > 0 or sel.lim is not None


def _byte_offset(sel: _ReadSelector) -> int:
    return max(0, sel.off or 0)


def limit_as_lines(sel: _ReadSelector) -> _ReadSelector:
    if sel.start is None or sel.lim is None or min(sel.start, sel.lim) < 1:
        return sel
    if _byte_offset(sel) or any(n is not None for n in (sel.end, sel.head, sel.tail)):
        return sel
    return sel._replace(end=sel.start + sel.lim - 1, lim=None)


def refused_combination(sel: _ReadSelector) -> str | None:
    groups = (
        sel.start is not None or sel.end is not None,
        reads_bytes(sel),
        sel.head is not None,
        sel.tail is not None,
    )
    if sum(groups) <= 1:
        return None
    calls = "; ".join(f"for {what}: {call}" for what, call in _calls(_possible(sel)))
    choice = f"Choose one, {calls}." if calls else "Give one of them, with a positive number."
    return (
        "One read takes one window. line_start, line_end, head and tail count lines; "
        f"offset and limit count bytes. {choice}"
    )


def _possible(sel: _ReadSelector) -> _ReadSelector:
    start, end, lim, head, tail = (
        number if number is not None and number > 0 else None
        for number in (sel.start, sel.end, sel.lim, sel.head, sel.tail)
    )
    if start is not None and end is not None and start > end:
        end = None
    return sel._replace(start=start, end=end, lim=lim, head=head, tail=tail)


def _calls(sel: _ReadSelector) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    count = sel.lim if sel.lim is not None else sel.head
    if sel.start is not None:
        if sel.end is not None:
            calls.append(_line_range(sel.start, sel.end))
        if count is not None:
            calls.append(_line_count(sel.start, count))
        if sel.end is None and count is None:
            calls.append((f"everything from line {sel.start}", f"line_start={sel.start}"))
    elif sel.end is not None:
        first = 1 if sel.lim is None else max(1, sel.end - sel.lim + 1)
        calls.append(_line_range(first, sel.end))
    if _byte_offset(sel):
        length = "" if sel.lim is None else f", limit={sel.lim}"
        calls.append((f"bytes from byte {sel.off}", f"offset={sel.off}{length}"))
    elif sel.lim is not None and sel.start is None and sel.end is None:
        calls.append((f"the first {sel.lim} bytes", f"limit={sel.lim}"))
    if sel.head is not None and sel.start is None:
        calls.append((f"the first {sel.head} lines", f"head={sel.head}"))
    if sel.tail is not None:
        calls.append((f"the last {sel.tail} lines", f"tail={sel.tail}"))
    return calls


def _line_range(first: int, last: int) -> tuple[str, str]:
    return f"lines {first} to {last}", f"line_start={first}, line_end={last}"


def _line_count(first: int, count: int) -> tuple[str, str]:
    call = f"line_start={first}, line_end={first + count - 1}"
    return f"{count} lines from line {first}", call


def lines_note(start: int, meta: dict[str, object]) -> str:
    returned, total = meta.get("returned_lines"), meta.get("total_lines")
    if not isinstance(returned, int) or returned < 1:
        return f"Nothing to read from line {start}: the file has {total} lines."
    return (
        "With line_start, limit counts lines: "
        f"this is lines {start}-{start + returned - 1} of {total}."
    )


def bytes_note(offset: int, limit: int | None, meta: dict[str, object]) -> str | None:
    if limit is None or not 1 <= limit <= _LIKELY_MEANT_AS_LINES or not meta.get("truncated"):
        return None
    what, call = _line_count(max(1, offset), limit)
    return (
        "Without line_start, offset and limit count bytes: "
        f"this is {limit} bytes from byte {offset}. For {what}: {call}."
    )


__all__ = ["bytes_note", "limit_as_lines", "lines_note", "reads_bytes", "refused_combination"]
