from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.mcp.tools.answer_limit import AnswerLimit


def _bytes(text: str) -> int:
    return len(text.encode(errors="replace"))


def first_part(text: str, room: AnswerLimit, size: Callable[[str], int] = _bytes) -> str:
    low, high = min(1, len(text)), min(len(text), room.size)
    while low < high:
        middle = (low + high + 1) // 2
        if size(text[:middle]) <= room.size:
            low = middle
        else:
            high = middle - 1
    lines = text[:low].split("\n")
    part = (
        text[:low]
        if len(lines) <= room.lines
        else "\n".join([*lines[: max(1, room.lines - 1)], ""])
    )
    return part if part == text else part[: part.rfind("\n") + 1] or part


__all__ = ["first_part"]
