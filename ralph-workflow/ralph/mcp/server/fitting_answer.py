from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final, cast

from loguru import logger

from ralph.checked_accessors import as_object_dict, as_object_list
from ralph.mcp.server.file_answer_parts import fitting_file_part, fitting_files, read_file_call
from ralph.mcp.server.first_part import first_part
from ralph.mcp.tools._exec_output_spill import spill_output
from ralph.mcp.tools.exec import resolve_spill_dir
from ralph.mcp.tools.names import READ_FILE_TOOL, READ_MULTIPLE_FILES_TOOL

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from ralph.mcp.tools.answer_limit import AnswerLimit
    from ralph.workspace.protocol import Workspace

_BETWEEN_BLOCKS: Final = "\n\n"
_ROOM_FOR_THE_NOTE: Final = 2_000
_LINES_FOR_THE_NOTE: Final = 12
_SMALLEST_ROOM: Final = 1_000
_LONG_FIELD: Final = 1_000


def fit_answer(
    payload: dict[str, object],
    notices: Sequence[str],
    *,
    tool: str,
    arguments: Mapping[str, object],
    workspace: Workspace,
    limit: AnswerLimit | None,
) -> None:
    content = payload.get("content")
    if limit is None or not isinstance(content, list):
        return
    blocks = as_object_list(cast("object", content))
    texts = [text for text in map(_text_of, blocks) if text is not None]
    if not texts or limit.fits(_BETWEEN_BLOCKS.join([*texts, *notices])):
        return
    taken = _BETWEEN_BLOCKS.join(["", *notices])
    room = limit._replace(
        size=max(
            _SMALLEST_ROOM, limit.size - len(taken.encode(errors="replace")) - _ROOM_FOR_THE_NOTE
        ),
        lines=max(1, limit.lines - taken.count("\n") - _LINES_FOR_THE_NOTE),
    )
    fitted = None
    if len(texts) == 1 and not payload.get("isError"):
        if tool == READ_FILE_TOOL:
            fitted = fitting_file_part(texts[0], arguments, workspace, room)
        elif tool == READ_MULTIPLE_FILES_TOOL:
            fitted = fitting_files(texts[0], room)
    if fitted is None:
        fitted = _first_part_of_a_saved_answer(texts, workspace, room)
    first = next(index for index, block in enumerate(blocks) if _text_of(block) is not None)
    others = [block for block in blocks[first:] if _text_of(block) is None]
    payload["content"] = [
        *blocks[:first],
        *({"type": "text", "text": text} for text in fitted),
        *others,
    ]


def _text_of(block: object) -> str | None:
    fields = as_object_dict(block) if isinstance(block, dict) else None
    text = fields.get("text") if fields and fields.get("type") == "text" else None
    return text if isinstance(text, str) else None


def _first_part_of_a_saved_answer(
    texts: Sequence[str], workspace: Workspace, room: AnswerLimit
) -> tuple[str, ...]:
    answer = _BETWEEN_BLOCKS.join(map(_in_lines, texts))
    part = first_part(answer, room)
    shown, total = len(part.encode(errors="replace")), len(answer.encode(errors="replace"))
    if shown == total:
        return (answer,)
    about = f"[Ralph Workflow: this is the first part of the answer, {shown} of {total} bytes."
    try:
        folder = resolve_spill_dir(workspace, None)
        path = spill_output(answer, folder).relative_to(folder.parent.parent).as_posix()
    except OSError as exc:
        logger.warning("An answer of {} bytes could not be saved: {}", total, exc)
        return part, f"{about} The rest could not be saved: {exc}. Ask for less at a time.]"
    rest = read_file_call(path, {"offset": shown})
    end = read_file_call(path, {"tail": 100})
    return part, f"{about} The rest: {rest}. Only the end: {end}.]"


def _in_lines(text: str) -> str:
    try:
        answer: object = json.loads(text)
    except ValueError:
        return text
    if not isinstance(answer, dict):
        return json.dumps(answer, indent=1, ensure_ascii=False)
    fields = as_object_dict(cast("object", answer)) or {}
    long = {
        name: value
        for name, value in fields.items()
        if isinstance(value, str) and len(value) > _LONG_FIELD
    }
    short = {name: value for name, value in fields.items() if name not in long}
    return "\n\n".join(
        [
            json.dumps(short, indent=1, ensure_ascii=False),
            *(f"{name}:\n{value}" for name, value in long.items()),
        ]
    )


__all__ = ["fit_answer"]
