from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.checked_accessors import as_mapping
from ralph.mcp.explore._narrowing import coerce_int
from ralph.mcp.tools.bridge._argument_spelling import spelling
from ralph.mcp.tools.bridge._argument_values import require_same_value

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from ralph.mcp.tools.bridge._types import JsonObject

    type _Meaning = Callable[[JsonObject, JsonObject], None]

_OLD_TEXT: Final[frozenset[str]] = frozenset(
    {"oldtext", "oldstring", "oldstr", "oldcontent", "search", "find"}
)
_NEW_TEXT: Final[frozenset[str]] = frozenset(
    {"newtext", "newstring", "newstr", "newcontent", "replacement", "replace"}
)
_LINE_COUNTS: Final[frozenset[str]] = frozenset(
    {"linecount", "linerange", "lines", "maxlines", "numberoflines", "numlines", "totallines"}
)
_OTHER_WINDOWS: Final[frozenset[str]] = frozenset({"offset", "limit", "head", "tail"})
_CERTAINLY_MILLISECONDS: Final[int] = 10_000


def give_leftovers_their_meaning(
    properties: Mapping[str, object], named: JsonObject, unknown: JsonObject
) -> None:
    for name, meaning in _MEANINGS:
        if name in properties and unknown:
            meaning(named, unknown)


def _one_edit(named: JsonObject, unknown: JsonObject) -> None:
    given = named.get("edits", [{}])
    entries = [dict(as_mapping(entry)) for entry in _dicts(given)]
    beside = {
        name: value for name, value in unknown.items() if value is not None and "." not in name
    }
    old = [name for name in beside if spelling(name) in _OLD_TEXT]
    new = [name for name in beside if spelling(name) in _NEW_TEXT]
    every = [name for name in beside if spelling(name) == "replaceall"]
    if "edits" not in named and isinstance(named.get("target"), str):
        beside["target"] = named["target"]
        old.append("target")
        new = new or [name for name in beside if spelling(name) == "content"]
    if not entries or ((old or new) and len(entries) > 1):
        return
    if not all(isinstance(beside[name], str) for name in (*old, *new)):
        return
    for wanted, sources in (("oldText", old), ("newText", new), ("replaceAll", every)):
        for name in sources:
            require_same_value((sources[0], beside[sources[0]]), (name, beside[name]))
        for index, entry in enumerate(entries if sources else []):
            value = beside[sources[0]]
            inner = entry.setdefault(wanted, value)
            require_same_value((sources[0], value), (f"edits[{index}].{wanted}", inner))
    if "edits" not in named and not entries[0].keys() >= {"oldText", "newText"}:
        return
    named["edits"] = entries
    for name in (*old, *new, *every):
        named.pop(name, None)
        unknown.pop(name, None)


def _dicts(value: object) -> list[dict[object, object]]:
    if not isinstance(value, list):
        return []
    entries: list[object] = value
    found = [entry for entry in entries if isinstance(entry, dict)]
    return found if len(found) == len(entries) else []


def _line_window(named: JsonObject, unknown: JsonObject) -> None:
    given = [name for name, value in unknown.items() if _is_line_count(name, value)]
    if not given or any(name in named for name in _OTHER_WINDOWS):
        return
    windows = [_window(unknown[name], named.get("line_start", 1)) for name in given]
    first = windows[0]
    if first is None or None in windows:
        return
    for name, window in zip(given, windows, strict=True):
        require_same_value((given[0], first), (name, window))
    if isinstance(unknown[given[0]], list) and "line_start" in named:
        require_same_value((given[0], first[0]), ("line_start", named["line_start"]))
    require_same_value((given[0], first[1]), ("line_end", named.get("line_end", first[1])))
    named.update({"line_start": first[0], "line_end": first[1]})
    for name in given:
        del unknown[name]


def _is_line_count(name: str, value: object) -> bool:
    return value is not None and spelling(name) in _LINE_COUNTS


def _window(value: object, start: object) -> tuple[int, int] | None:
    if isinstance(value, list):
        bounds: list[object] = value
        match [_whole_number(bound) for bound in bounds]:
            case [int(first), int(last)]:
                return first, last
            case _:
                return None
    first_line = _whole_number(start)
    count = _whole_number(value)
    if first_line is None or not count:
        return None
    return max(first_line, 1), max(first_line, 1) + count - 1


def _context_on_both_sides(named: JsonObject, unknown: JsonObject) -> None:
    lines = _whole_number(unknown.get("context"))
    if lines is None:
        return
    for side in ("context_before", "context_after"):
        require_same_value(("context", lines), (side, named.setdefault(side, lines)))
    del unknown["context"]


def _milliseconds(named: JsonObject, unknown: JsonObject) -> None:
    timeout = _whole_number(unknown.get("timeout"))
    if timeout is None or timeout < _CERTAINLY_MILLISECONDS:
        return
    given = named.setdefault("timeout_ms", timeout)
    require_same_value(("timeout", timeout), ("timeout_ms", given))
    del unknown["timeout"]


def _whole_number(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | str):
        return None
    if isinstance(value, str) and not value.isdecimal():
        return None
    return coerce_int(value)


_MEANINGS: Final[tuple[tuple[str, _Meaning], ...]] = (
    ("edits", _one_edit),
    ("line_start", _line_window),
    ("context_before", _context_on_both_sides),
    ("max_runtime_ms", _milliseconds),
)

__all__ = ["give_leftovers_their_meaning"]
