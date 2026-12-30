from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final

from ralph.checked_accessors import as_mapping
from ralph.mcp.tools.invalid_params_error import InvalidParamsError

if TYPE_CHECKING:
    from ralph.mcp.tools.bridge._types import JsonObject

_OTHER_NAMES: Final[dict[str, str]] = {
    "byteoffset": "offset",
    "cmd": "command",
    "commandline": "command",
    "commit": "ref",
    "commithash": "ref",
    "commitish": "ref",
    "commitorobject": "ref",
    "commitorref": "ref",
    "destination": "dest",
    "dst": "dest",
    "endline": "line_end",
    "filepath": "path",
    "limit": "count",
    "maxcount": "count",
    "maxresults": "limit",
    "n": "count",
    "newstr": "newText",
    "newstring": "newText",
    "object": "ref",
    "objectref": "ref",
    "oldstr": "oldText",
    "oldstring": "oldText",
    "query": "pattern",
    "rev": "ref",
    "revision": "ref",
    "source": "src",
    "startline": "line_start",
    "timeoutms": "wait_ms",
}
_DIRECTORY_ADVICE: Final[str] = (
    "Commands start in the workspace root; to run one elsewhere, begin it with 'cd DIR && '."
)
_ADVICE: Final[dict[tuple[str, str], str]] = {
    ("exec", "cwd"): _DIRECTORY_ADVICE,
    ("exec", "workdir"): _DIRECTORY_ADVICE,
    ("exec", "workingdir"): _DIRECTORY_ADVICE,
    ("exec", "workingdirectory"): _DIRECTORY_ADVICE,
    ("git_diff", "path"): "To limit the diff to paths, pass args: ['--', PATH].",
    ("git_diff", "paths"): "To limit the diff to paths, pass args: ['--', PATH].",
    ("git_diff", "filepath"): "To limit the diff to paths, pass args: ['--', PATH].",
}


def with_schema_names(tool: str, schema: JsonObject, params: JsonObject) -> JsonObject:
    properties = _mapping_at(schema, "properties")
    if properties is None:
        return params
    unknown: list[str] = []
    named = _renamed(params, properties, unknown, prefix="")
    for name, value in named.items():
        entry_properties = _entry_properties(properties[name]) if name in properties else None
        if entry_properties is None or not isinstance(value, list):
            continue
        entries: list[object] = value
        named[name] = [
            _renamed(as_mapping(entry), entry_properties, unknown, prefix=f"{name}[{index}].")
            if isinstance(entry, dict)
            else entry
            for index, entry in enumerate(entries)
        ]
    if unknown:
        raise InvalidParamsError(_unknown_message(tool, unknown, properties))
    return named


def _renamed(
    given: Mapping[str, object],
    properties: Mapping[str, object],
    unknown: list[str],
    *,
    prefix: str,
) -> JsonObject:
    by_spelling = {_spelling(name): name for name in properties}
    named: JsonObject = {name: value for name, value in given.items() if name in properties}
    for name, value in given.items():
        if name in properties:
            continue
        spelling = _spelling(name)
        meant = by_spelling.get(spelling) or _OTHER_NAMES.get(spelling)
        if meant is None or meant not in properties or meant in named:
            unknown.append(f"{prefix}{name}")
        else:
            named[meant] = value
    return named


def _unknown_message(tool: str, unknown: list[str], properties: Mapping[str, object]) -> str:
    accepted = ", ".join(_shown(name, schema) for name, schema in properties.items()) or "none"
    advice: list[str] = []
    for name in unknown:
        hint = _ADVICE.get((tool, _spelling(name)))
        if hint is not None and hint not in advice:
            advice.append(hint)
    return " ".join(
        (
            f"{tool} does not accept: {', '.join(unknown)}. Accepted arguments: {accepted}.",
            *advice,
        )
    )


def _shown(name: str, schema: object) -> str:
    entry_properties = _entry_properties(schema)
    if entry_properties is None:
        return name
    return f"{name} (list of {{{', '.join(entry_properties)}}})"


def _entry_properties(schema: object) -> Mapping[str, object] | None:
    items = _mapping_at(schema, "items")
    return None if items is None else _mapping_at(items, "properties")


def _mapping_at(schema: object, key: str) -> Mapping[str, object] | None:
    if not isinstance(schema, Mapping):
        return None
    value = as_mapping(schema).get(key)
    return as_mapping(value) if isinstance(value, Mapping) else None


def _spelling(name: str) -> str:
    return "".join(char for char in name.lower() if char.isalnum())


__all__ = ["with_schema_names"]
