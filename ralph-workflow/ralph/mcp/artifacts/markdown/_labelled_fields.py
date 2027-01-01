from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


def text_before(label: str, text: str) -> str | None:
    found = re.search(re.escape(label), text, re.IGNORECASE)
    return None if found is None else text[: found.start()]


def labelled_fields(text: str, labels: Sequence[str]) -> tuple[str, dict[str, str]]:
    flat = " ".join(text.split())
    marks: list[tuple[str, int, int]] = []
    position = 0
    for label in labels:
        found = re.compile(re.escape(label), re.IGNORECASE).search(flat, position)
        if found is not None:
            marks.append((label, found.start(), found.end()))
            position = found.end()
    ends = [*(start for _label, start, _end in marks), len(flat)]
    fields = {
        label: flat[end:until].strip()
        for (label, _start, end), until in zip(marks, ends[1:], strict=True)
    }
    return flat[: ends[0]].strip(), fields


def without_full_stop(field: str) -> str:
    return field.removesuffix(".").rstrip()
