from __future__ import annotations

from typing import NamedTuple


class FoundLine(NamedTuple):
    path: str
    number: int
    text: str
    match_start: int | None
    cut: str | None = None
