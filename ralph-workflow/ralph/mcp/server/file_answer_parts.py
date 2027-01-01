from __future__ import annotations

import json
import re
import sys
from typing import TYPE_CHECKING, Final, NamedTuple, cast

from ralph.checked_accessors import as_object_dict, as_object_list
from ralph.mcp.server.first_part import first_part
from ralph.mcp.tools.client_tool_names import client_tool_name
from ralph.mcp.tools.names import READ_FILE_TOOL, READ_MULTIPLE_FILES_TOOL
from ralph.mcp.tools.workspace._read_window import limit_as_lines
from ralph.mcp.tools.workspace._utils import (
    FULL_READ_DEFAULT_MAX_BYTES,
    _int_param,
    _ReadSelector,
    normalize_relative_path,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from ralph.mcp.tools.answer_limit import AnswerLimit
    from ralph.workspace.protocol import Workspace

_LINE_END: Final = re.compile(r"\r\n|\r|\n")
_SHARE_FOR_NAMES: Final = 10


class _Lines(NamedTuple):
    first: int
    number: int


def fitting_file_part(
    text: str, arguments: Mapping[str, object], workspace: Workspace, room: AnswerLimit
) -> tuple[str, ...] | None:
    window = limit_as_lines(_ReadSelector.from_params(dict(arguments)))
    try:
        answer = None if _is_the_bare_file(arguments, window, workspace) else _decoded(text)
        return _file_part(text, arguments, window, answer, workspace, room)
    except (OSError, ValueError):
        return None


def _is_the_bare_file(
    arguments: Mapping[str, object], window: _ReadSelector, workspace: Workspace
) -> bool:
    path = arguments.get("path")
    if window.is_active() or arguments.get("return_metadata") or not isinstance(path, str):
        return False
    size = _count(workspace.stat(normalize_relative_path(path)), "size_bytes")
    return size <= _int_param(dict(arguments), "max_bytes", FULL_READ_DEFAULT_MAX_BYTES)


def _file_part(
    text: str,
    arguments: Mapping[str, object],
    window: _ReadSelector,
    answer: dict[str, object] | None,
    workspace: Workspace,
    room: AnswerLimit,
) -> tuple[str, ...] | None:
    path = arguments.get("path") if answer is None else answer.get("path")
    content = text if answer is None else answer.get("content")
    if not isinstance(path, str) or not isinstance(content, str):
        return None
    file = normalize_relative_path(path)
    room = room._replace(size=max(1, room.size - len(json.dumps(path))))

    def size(part: str) -> int:
        return len(part.encode() if answer is None else json.dumps(answer | {"content": part}))

    lines = _lines_read(window, answer or {}, content)
    if lines is None:
        start, end, content = _bytes_read(workspace, file, window, answer or {}, room)
        part = first_part(content, room, size)
    else:
        part = first_part(content, room, size)
        if "\n" in part:
            shown = part.count("\n")
            next_lines = {
                "line_start": lines.first + shown,
                "line_end": lines.first + lines.number - 1,
            }
            return _with_next_part(part, answer, path, next_lines, {"returned_lines": shown})
        whole, _ = workspace.read_bytes(file, max_bytes=sys.maxsize)
        start, end = _bytes_of(lines, whole)
    shown = len(part.encode())
    next_bytes = {
        "offset": start + shown,
        **({} if end is None else {"limit": end - start - shown}),
    }
    return _with_next_part(part, answer, path, next_bytes, {"returned_bytes": shown})


def _decoded(text: str) -> dict[str, object] | None:
    answer: object = json.loads(text)
    return as_object_dict(answer) if isinstance(answer, dict) else None


def _count(fields: Mapping[str, object], name: str) -> int:
    value = fields.get(name)
    return value if isinstance(value, int) else 0


def _lines_read(window: _ReadSelector, answer: Mapping[str, object], content: str) -> _Lines | None:
    count = content.count("\n") + (not content.endswith("\n"))
    if "start_line" in answer:
        first = _count(answer, "start_line") - _count(answer, "context_lines")
        return _Lines(max(1, first), count)
    if window.tail is not None:
        return _Lines(_count(answer, "total_lines") - count + 1, count)
    if window.start is not None or window.end is not None or window.head is not None:
        return _Lines(max(1, window.start or 1), count)
    return None


def _bytes_read(
    workspace: Workspace,
    file: str,
    window: _ReadSelector,
    answer: Mapping[str, object],
    room: AnswerLimit,
) -> tuple[int, int | None, str]:
    offset = window.off or 0
    wanted = _count(answer, "returned_bytes")
    content, read = workspace.read_bytes(
        file, offset=offset, limit=min(wanted or 2 * room.size, 2 * room.size)
    )
    start = offset + _count(read, "returned_bytes") - len(content.encode())
    return start, offset + wanted if wanted else None, content


def _bytes_of(lines: _Lines, whole: str) -> tuple[int, int | None]:
    ends = [0, *(found.end() for found in _LINE_END.finditer(whole))]
    last = lines.first + lines.number - 1
    start = len(whole[: ends[lines.first - 1]].encode())
    return start, len(whole[: ends[last]].encode()) if last < len(ends) else None


def _with_next_part(
    part: str,
    answer: dict[str, object] | None,
    path: str,
    rest: Mapping[str, object],
    returned: Mapping[str, object],
) -> tuple[str, ...]:
    call = read_file_call(path, rest)
    if answer is None:
        return part, f"[Ralph Workflow: this is only the first part of the file. The rest: {call}]"
    kept = {name: value for name, value in answer.items() if not name.startswith("returned_")}
    following: dict[str, object] = {"content": part, "truncated": True, "next_part": call}
    return (json.dumps(kept | dict(returned) | following),)


def read_file_call(path: str, part: Mapping[str, object]) -> str:
    arguments: dict[str, object] = {"path": path, **part}
    return f"{client_tool_name(READ_FILE_TOOL)} {json.dumps(arguments)}"


def fitting_files(text: str, room: AnswerLimit) -> tuple[str, ...] | None:
    try:
        answer = _decoded(text)
    except ValueError:
        return None
    files = answer.get("files") if answer else None
    if answer is None or not isinstance(files, list):
        return None
    entries = as_object_list(cast("object", files))
    names_room = room.size // _SHARE_FOR_NAMES
    shown: list[object] = []
    spare = room.size - len(json.dumps(answer | {"files": shown})) - names_room
    left_out: list[int] = []
    for position, entry in enumerate(entries, start=1):
        cost = len(json.dumps(entry)) + 2
        if cost > spare:
            left_out.append(position)
            continue
        spare -= cost
        shown.append(entry)
    again = client_tool_name(READ_MULTIPLE_FILES_TOOL)
    first_files: dict[str, object] = {
        "files": shown,
        "truncated": True,
        "not_shown": _names(entries, left_out, names_room),
        "next_part": (
            f"Entries {_ranges(left_out)} of your list did not fit. Call {again} again "
            f"with these, or {client_tool_name(READ_FILE_TOOL)} for one large file: "
            "it gives such a file in parts."
        ),
    }
    return (json.dumps(answer | first_files),)


def _names(entries: Sequence[object], positions: Sequence[int], room: int) -> list[str]:
    names: list[str] = []
    for position in positions:
        entry = entries[position - 1]
        fields = (as_object_dict(entry) if isinstance(entry, dict) else None) or {}
        content = fields.get("content")
        size = len(content.encode()) if isinstance(content, str) else 0
        names.append(f"{position}: {fields.get('path')}, {size} bytes")
        if len(json.dumps(names)) > room:
            return names[:-1]
    return names


def _ranges(positions: Sequence[int]) -> str:
    groups: list[list[int]] = []
    for position in positions:
        if groups and position == groups[-1][-1] + 1:
            groups[-1].append(position)
        else:
            groups.append([position])
    return ", ".join(
        str(group[0]) if len(group) == 1 else f"{group[0]}-{group[-1]}" for group in groups
    )


__all__ = ["fitting_file_part", "fitting_files", "read_file_call"]
