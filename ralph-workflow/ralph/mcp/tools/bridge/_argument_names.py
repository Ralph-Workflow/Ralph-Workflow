from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final, NamedTuple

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
    "workdir": "cwd",
    "workingdir": "cwd",
    "workingdirectory": "cwd",
}
_WITHOUT_EFFECT: Final[frozenset[str]] = frozenset(
    {
        "description",
        "includegraphcontext",
        "maxoutputchars",
        "maxoutputtokens",
        "maxsnippetlines",
        "reason",
        "returnevidenceids",
        "servername",
        "toolaction",
        "toolname",
        "toolsummary",
        "useindex",
        "waitmsbeforeasync",
    }
)
_VALUES_WITHOUT_EFFECT: Final[dict[str, object]] = {
    "cached": False,
    "dedupebysymbol": False,
    "isdaemon": False,
    "rankby": "match",
    "replaceall": False,
}
_TOOLS_THAT_REPORT_TEXT: Final[frozenset[str]] = frozenset(
    {"coordinate", "declare_complete", "report_progress"}
)
_ADVICE: Final[dict[tuple[str, str], str]] = {
    ("git_diff", "path"): "To limit the diff to paths, pass args: ['--', PATH].",
    ("git_diff", "paths"): "To limit the diff to paths, pass args: ['--', PATH].",
    ("git_diff", "filepath"): "To limit the diff to paths, pass args: ['--', PATH].",
    ("exec_wait", "maxruntimems"): "The job keeps the limit it was started with.",
}


class NamedArguments(NamedTuple):
    params: JsonObject
    note: str | None


def with_schema_names(tool: str, schema: JsonObject, params: JsonObject) -> NamedArguments:
    properties = _mapping_at(schema, "properties")
    if properties is None:
        return NamedArguments(params, None)
    unknown: dict[str, object] = {}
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
    refused = [name for name in unknown if not _is_without_effect(tool, name, unknown[name])]
    if refused:
        raise InvalidParamsError(_unknown_message(tool, refused, properties))
    return NamedArguments(named, _ignored_note(tool, list(unknown)) if unknown else None)


def _renamed(
    given: Mapping[str, object],
    properties: Mapping[str, object],
    unknown: dict[str, object],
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
        if meant is None or meant not in properties or named.get(meant, value) != value:
            unknown[f"{prefix}{name}"] = value
        else:
            named[meant] = value
    return named


def _is_without_effect(tool: str, name: str, value: object) -> bool:
    spelling = _spelling(name.rpartition(".")[2])
    if value is None or (tool, spelling) == ("exec_wait", "maxruntimems"):
        return True
    if spelling in _VALUES_WITHOUT_EFFECT:
        return value == _VALUES_WITHOUT_EFFECT[spelling]
    return spelling in _WITHOUT_EFFECT and tool not in _TOOLS_THAT_REPORT_TEXT


def _ignored_note(tool: str, ignored: list[str]) -> str:
    return " ".join(
        (
            f"Note: {tool} has no such argument and ignored {', '.join(ignored)}.",
            *_advice(tool, ignored),
        )
    )


def _unknown_message(tool: str, unknown: list[str], properties: Mapping[str, object]) -> str:
    accepted = ", ".join(_shown(name, schema) for name, schema in properties.items()) or "none"
    return " ".join(
        (
            f"{tool} does not accept: {', '.join(unknown)}. Accepted arguments: {accepted}.",
            *_advice(tool, unknown),
        )
    )


def _advice(tool: str, names: list[str]) -> list[str]:
    keys = [(tool, _spelling(name)) for name in names]
    return sorted({_ADVICE[key] for key in keys if key in _ADVICE})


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


__all__ = ["NamedArguments", "with_schema_names"]
