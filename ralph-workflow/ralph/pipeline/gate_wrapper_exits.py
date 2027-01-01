from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

_WRAPPER_EXIT: Final = re.compile(
    r"^\W*(?:error:? |ELIFECYCLE\s+)"
    r"(?:script \"[^\"]+\" exited with code|Command failed with exit code) (?:137|143)\.?\s*$"
)
_PASSING_PROGRESS = r"[.sSx*]*"
_LIMIT: Final = re.compile(
    rf"^{_PASSING_PROGRESS}TIMEOUT: command exceeded \d+(?:\.\d+)?s limit"
    r"(?: \(\d+(?:\.\d+)?s elapsed\))?\.?\s*$"
)
_BEFORE_THE_LIMIT: Final = re.compile(rf"^(?:\$ \S.*|{_PASSING_PROGRESS}(?:\s*\[\s*\d+%\])?)\s*$")
_AFTER_THE_LIMIT: Final = re.compile(r"^(?:Enforcement mechanism|Requirement): \S")


def _only_its_limit_ended(block: Sequence[str], step: str) -> bool:
    limits = [at for at, line in enumerate(block) if _LIMIT.match(line)]
    if not limits:
        return False
    return all(
        _WRAPPER_EXIT.match(line)
        or not line.strip()
        or (at < limits[0] and (line.strip() == step or _BEFORE_THE_LIMIT.match(line)))
        or (at > limits[0] and _AFTER_THE_LIMIT.match(line))
        for at, line in enumerate(block)
        if at != limits[0]
    )


def without_wrapper_exits_at_a_limit(
    lines: Sequence[str], result_of: Callable[[str], tuple[str, bool] | None]
) -> Sequence[str]:
    wrappers = [
        at for at, line in enumerate(lines) if "code 1" in line and _WRAPPER_EXIT.match(line)
    ]
    if not wrappers:
        return lines
    kept, start = list(lines), 0
    for end, line in enumerate(lines):
        result = result_of(line)
        if result is None:
            continue
        step, failed = result
        if failed and _only_its_limit_ended(lines[start:end], step):
            for at in wrappers:
                if start <= at < end:
                    kept[at] = ""
        start = end + 1
    return kept


__all__ = ["without_wrapper_exits_at_a_limit"]
