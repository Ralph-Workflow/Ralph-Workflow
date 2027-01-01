from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Final

from ralph.mcp.artifacts.markdown._labelled_fields import (
    labelled_fields,
    text_before,
    without_full_stop,
)

ESCAPE: Final = "escape"
FALSE_ALARM: Final = "false_alarm"
DUPLICATE: Final = "duplicate"
_KINDS: Final = (ESCAPE, FALSE_ALARM, "wrong_statement", "repeated_check")
_EXCERPT: Final = 80

TrackedFile = Callable[[str], bool]


def no_file_is_tracked(_path: str) -> bool:
    return False


def _declared(text: str, label: str) -> str:
    before, fields = labelled_fields(text_before("Criterion:", text) or "", ("Kind:", "Input:"))
    if before or "Kind:" not in fields:
        return ""
    return without_full_stop(fields.get(label, "")).strip("` ")


def declared_kind(text: str) -> str:
    kind = _declared(text, "Kind:").casefold()
    return kind if kind in _KINDS else ""


def unreadable_kinds(texts: Iterable[str]) -> tuple[str, ...]:
    return tuple(
        f"Ralph Workflow cannot read the kind in '{text[:_EXCERPT]}'. Start the item with "
        f"'Kind: <kind>.' spelled as one of these: {', '.join(_KINDS)}. Without a kind the item "
        "counts as an escape"
        for text in sorted(set(texts))
        if "kind:" in (text_before("Criterion:", text) or "").casefold() and not declared_kind(text)
    )


def names_a_project_file(text: str, is_tracked: TrackedFile) -> bool:
    path = _declared(text, "Input:")
    return bool(path) and is_tracked(path)
