from __future__ import annotations

import re
from typing import Final

_HALF_CHARACTER: Final = re.compile(r"[\ud800-\udfff]")


def half_character_in(text: str) -> str | None:
    found = _HALF_CHARACTER.search(text)
    if found is None:
        return None
    before = text[: found.start()]
    line = before.count("\n") + 1
    column = found.start() - (before.rfind("\n") + 1) + 1
    return f"half a character (\\u{ord(found.group()):04x}) at line {line}, column {column}"


__all__ = ["half_character_in"]
