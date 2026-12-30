from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from ralph.mcp.artifacts.markdown import Diagnostic

_SHOWN: Final = 10
_NAMED_LINES: Final = 10
_SEVERITY_ORDER: Final = {"error": 0, "warning": 1, "info": 2}
_FRONTMATTER_FENCE_RULES: Final = frozenset({"MD002", "MD007"})


def shown_diagnostics(diagnostics: list[Diagnostic]) -> list[Diagnostic]:
    ordered = sorted(diagnostics, key=_importance)
    if len(ordered) <= _SHOWN:
        return ordered
    kinds: defaultdict[tuple[str, str], list[int]] = defaultdict(list)
    for index, item in enumerate(ordered):
        kinds[item.severity, item.rule_id].append(index)
    shown: dict[int, Diagnostic] = {}
    room = _SHOWN - len(kinds)
    for indexes in sorted(kinds.values(), key=len):
        extra = min(max(0, room), len(indexes) - 1)
        room -= extra
        kept, left_out = indexes[: extra + 1], indexes[extra + 1 :]
        for index in kept:
            shown[index] = ordered[index]
        if left_out:
            last = kept[-1]
            shown[last] = _with_rest(ordered[last], [ordered[index] for index in left_out])
    return [shown[index] for index in sorted(shown)]


def _importance(diagnostic: Diagnostic) -> tuple[int, bool]:
    return (
        _SEVERITY_ORDER[diagnostic.severity],
        diagnostic.rule_id not in _FRONTMATTER_FENCE_RULES,
    )


def _with_rest(diagnostic: Diagnostic, left_out: list[Diagnostic]) -> Diagnostic:
    lines = sorted({item.line for item in left_out})
    named = ", ".join(str(line) for line in lines[:_NAMED_LINES])
    more = ", ..." if len(lines) > _NAMED_LINES else ""
    return replace(
        diagnostic,
        message=(
            f"{diagnostic.message} (and {len(left_out)} more of the same kind, line {named}{more})"
        ),
    )


__all__ = ["shown_diagnostics"]
