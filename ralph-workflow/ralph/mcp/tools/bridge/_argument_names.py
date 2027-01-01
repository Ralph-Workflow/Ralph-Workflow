from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.checked_accessors import as_mapping
from ralph.mcp.tools._git_stat_advice import stat_advice
from ralph.mcp.tools.bridge._argument_advice import advice_on_ignored, advice_on_refused
from ralph.mcp.tools.bridge._argument_meanings import give_leftovers_their_meaning
from ralph.mcp.tools.bridge._argument_missing import refuse_missing, shown_names
from ralph.mcp.tools.bridge._argument_spelling import spelling
from ralph.mcp.tools.bridge._argument_values import different_values, is_same_path, is_same_value
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client
from ralph.mcp.tools.invalid_params_error import InvalidParamsError

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.tools.bridge._types import JsonObject

_OTHER_NAMES: Final[dict[str, tuple[str, ...]]] = {
    "body": ("content",),
    "byteoffset": ("offset",),
    "cached": ("staged",),
    "cmd": ("command",),
    "commandline": ("command",),
    "commit": ("ref",),
    "commithash": ("ref",),
    "commitish": ("ref",),
    "commitorobject": ("ref",),
    "commitorref": ("ref",),
    "commitrange": ("ref",),
    "description": ("note",),
    "destination": ("dest",),
    "directory": ("path",),
    "directorypath": ("path",),
    "dst": ("dest",),
    "end": ("line_end",),
    "endline": ("line_end",),
    "file": ("path",),
    "filepath": ("path",),
    "filepaths": ("path", "paths"),
    "filepattern": ("include", "pattern"),
    "files": ("path", "paths"),
    "find": ("oldText",),
    "glob": ("include", "pattern"),
    "limit": ("count",),
    "line": ("line_start",),
    "linenumber": ("line_start",),
    "lineoffset": ("line_start",),
    "markdown": ("content",),
    "maxcount": ("count", "limit"),
    "maxresults": ("limit",),
    "maxwaitms": ("wait_ms",),
    "message": ("summary", "note"),
    "n": ("count",),
    "newcontent": ("newText",),
    "newstr": ("newText",),
    "newstring": ("newText",),
    "object": ("ref",),
    "objectref": ("ref",),
    "oldcontent": ("oldText",),
    "oldstr": ("oldText",),
    "oldstring": ("oldText",),
    "paths": ("path",),
    "query": ("pattern",),
    "range": ("ref",),
    "relativepath": ("path",),
    "replace": ("newText",),
    "replacement": ("newText",),
    "repopath": ("cwd",),
    "rev": ("ref",),
    "revision": ("ref",),
    "revisionrange": ("ref",),
    "root": ("path",),
    "rootdir": ("path",),
    "rootpath": ("path",),
    "search": ("oldText",),
    "source": ("src",),
    "startline": ("line_start",),
    "stopline": ("line_end",),
    "summary": ("note",),
    "target": ("oldText",),
    "text": ("content",),
    "timeoutms": ("wait_ms",),
    "type": ("artifact_type",),
    "workdir": ("cwd",),
    "workingdir": ("cwd",),
    "workingdirectory": ("cwd",),
}
_WITHOUT_EFFECT: Final[frozenset[str]] = frozenset(
    {
        "description",
        "includegraphcontext",
        "linenumbers",
        "maxbytes",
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
_VALUES_WITHOUT_EFFECT: Final[dict[str, tuple[object, ...]]] = {
    "dedupebysymbol": (False,),
    "edittype": ("exact", "replace"),
    "isdaemon": (False,),
    "maxcount": (1,),
    "overwrite": (True,),
    "rankby": ("hybrid", "match"),
}
_TOOLS_THAT_REPORT_TEXT: Final[frozenset[str]] = frozenset(
    {"coordinate", "declare_complete", "report_progress"}
)


class NamedArguments(NamedTuple):
    params: JsonObject
    note: str | None


def with_schema_names(
    tool: str, schema: JsonObject, params: JsonObject, root: Path | None
) -> NamedArguments:
    properties = _mapping_at(schema, "properties")
    if properties is None:
        return NamedArguments(params, None)
    unknown: JsonObject = {}
    given = _unwrapped(params)
    try:
        named = _in_schema_terms(properties, given, unknown, root)
    except InvalidParamsError as exc:
        raise InvalidParamsError(f"{tool}: {exc}") from exc
    refused = [name for name in unknown if not _is_without_effect(tool, name, unknown[name])]
    lists = [name for name in refused if name in properties]
    if lists:
        raise InvalidParamsError(f"{tool}: {shown_names(lists)} must be a single value, not list")
    if refused:
        asked = {name: unknown[name] for name in refused}
        message = _unknown_message(tool, asked, properties)
        raise InvalidParamsError(name_tools_for_connected_client(message))
    _refuse_missing_everywhere(tool, schema, named, given)
    return NamedArguments(named, _ignored_note(tool, list(unknown)) if unknown else None)


def _refuse_missing_everywhere(
    tool: str, schema: JsonObject, named: JsonObject, given: JsonObject
) -> None:
    refuse_missing(tool, _required_by(schema), named, given)
    properties = _mapping_at(schema, "properties") or {}
    for name, value in given.items():
        meant = _meant(name, properties)
        required = _required_by(_mapping_at(properties.get(meant or ""), "items"))
        if not required:
            continue
        pairs = zip(_objects_in(named.get(meant or "")), _objects_in(value), strict=False)
        for index, (entry, original) in enumerate(pairs):
            if entry is not None and original is not None:
                place = f"{tool}: {meant}[{index}]"
                refuse_missing(tool, required, entry, original, place=place)


def _objects_in(value: object) -> list[Mapping[str, object] | None]:
    if not isinstance(value, list):
        return []
    entries: list[object] = value
    return [as_mapping(entry) if isinstance(entry, dict) else None for entry in entries]


def _required_by(schema: object) -> list[str]:
    required = as_mapping(schema).get("required") if isinstance(schema, Mapping) else None
    if not isinstance(required, list):
        return []
    names: list[object] = required
    return [name for name in names if isinstance(name, str)]


def _in_schema_terms(
    properties: Mapping[str, object], params: JsonObject, unknown: JsonObject, root: Path | None
) -> JsonObject:
    has_cwd = any(_meant(name, properties) == "cwd" for name in params if params[name] is not None)
    folder = None if has_cwd else root
    named = _renamed(params, properties, unknown, prefix="", folder=folder)
    for name, value in named.items():
        entry_properties = _entry_properties(properties[name]) if name in properties else None
        if entry_properties is None or not isinstance(value, list):
            continue
        entries: list[object] = value
        named[name] = [
            _renamed(
                as_mapping(entry),
                entry_properties,
                unknown,
                prefix=f"{name}[{index}].",
                folder=folder,
            )
            if isinstance(entry, dict)
            else entry
            for index, entry in enumerate(entries)
        ]
    give_leftovers_their_meaning(properties, named, unknown)
    return named


def _unwrapped(params: JsonObject) -> JsonObject:
    by_spelling = {spelling(name): value for name, value in params.items()}
    inner = by_spelling.get("arguments")
    if len(by_spelling) < len(params):
        return params
    if isinstance(inner, dict) and by_spelling.keys() <= {"arguments", "servername", "toolname"}:
        return dict(as_mapping(inner))
    return params


def _renamed(
    given: Mapping[str, object],
    properties: Mapping[str, object],
    unknown: JsonObject,
    *,
    prefix: str,
    folder: Path | None,
) -> JsonObject:
    named: JsonObject = {}
    sources: dict[str, str] = {}
    in_schema = [name for name in given if name in properties]
    for name in (*in_schema, *(name for name in given if name not in properties)):
        value = given[name]
        meant = _meant(name, properties)
        if value is None and meant is not None:
            continue
        if meant is None or not _fits(value, properties[meant]):
            unknown[f"{prefix}{name}"] = value
            continue
        fitting = value if name == meant else _fitting(value, properties[meant])
        if meant not in named:
            named[meant] = fitting
            sources[meant] = f"{prefix}{name}"
        elif not _agree(meant, named[meant], fitting, folder):
            raise different_values(sources[meant], f"{prefix}{name}")
    return named


def _meant(name: str, properties: Mapping[str, object]) -> str | None:
    if name in properties:
        return name
    spelled = spelling(name)
    same_spelling = (candidate for candidate in properties if spelling(candidate) == spelled)
    candidates = (*same_spelling, *_OTHER_NAMES.get(spelled, ()))
    return next((candidate for candidate in candidates if candidate in properties), None)


def _agree(name: str, given: object, other: object, folder: Path | None) -> bool:
    if name == "path":
        return is_same_path(given, other, folder)
    return is_same_value(given, other)


def _fits(value: object, schema: object) -> bool:
    accepted = _accepted_types(schema)
    return not isinstance(value, list) or not accepted or "array" in accepted


def _fitting(value: object, schema: object) -> object:
    return [value] if isinstance(value, str) and _accepted_types(schema) == {"array"} else value


def _accepted_types(schema: object) -> set[object]:
    if not isinstance(schema, Mapping):
        return set()
    alternatives: object = as_mapping(schema).get("oneOf")
    if isinstance(alternatives, list):
        choices: list[object] = alternatives
        return {kind for choice in choices for kind in _accepted_types(choice)}
    kind = as_mapping(schema).get("type")
    return set() if kind is None else {kind}


def _is_without_effect(tool: str, name: str, value: object) -> bool:
    spelled = spelling(name.rpartition(".")[2])
    if value is None:
        return True
    if spelled in _VALUES_WITHOUT_EFFECT:
        return value in _VALUES_WITHOUT_EFFECT[spelled]
    return spelled in _WITHOUT_EFFECT and tool not in _TOOLS_THAT_REPORT_TEXT


def _ignored_note(tool: str, ignored: list[str]) -> str:
    return " ".join(
        (
            f"Note: {tool} has no such argument and ignored {shown_names(ignored)}.",
            *advice_on_ignored(tool, ignored),
        )
    )


def _unknown_message(tool: str, unknown: JsonObject, properties: Mapping[str, object]) -> str:
    accepted = ", ".join(_shown(name, schema) for name, schema in properties.items()) or "none"
    return " ".join(
        (
            f"{tool} does not accept: {shown_names(list(unknown))}. "
            f"Accepted arguments: {accepted}.",
            *advice_on_refused(tool, list(unknown)),
            *stat_advice(tool, *unknown, *unknown.values()),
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


__all__ = ["NamedArguments", "with_schema_names"]
