from __future__ import annotations

import re
from typing import Final

_RETRY_AFTER_FIELD: Final = re.compile(
    r"""["']?retry[_-]after["']?\s*[:=]\s*["']?(\d+(?:\.\d+)?)""", re.I
)
_RESET_AFTER_PHRASE: Final = re.compile(
    r"reset(?:s)?\s+(?:after|in)\s+(?:(\d+)\s*d\s*)?(?:(\d+)\s*h\s*)?(?:(\d+)\s*m\s*)?(?:(\d+)\s*s)?",
    re.I,
)
_SECONDS_PER_UNIT: Final = (86_400, 3_600, 60, 1)


def provider_stated_reset_ms(failure_text: str) -> int | None:
    retry_after = _RETRY_AFTER_FIELD.search(failure_text)
    if retry_after is not None:
        return int(float(retry_after.group(1)) * 1000)
    phrase = _RESET_AFTER_PHRASE.search(failure_text)
    if phrase is None:
        return None
    seconds = sum(
        int(amount) * unit
        for amount, unit in zip(phrase.groups(), _SECONDS_PER_UNIT, strict=True)
        if amount is not None
    )
    return seconds * 1000 if seconds > 0 else None


__all__ = ["provider_stated_reset_ms"]
