from __future__ import annotations

from typing import Final

from ralph.mcp.tools._flag_param import flag_param
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.text_edits._text_edit import TextEdit

_SHAPE: Final[str] = '{"oldText": "old", "newText": "new"}'


def parse_text_edits(params: dict[str, object]) -> list[TextEdit]:
    edits_param = params.get("edits")
    if not isinstance(edits_param, list) or len(edits_param) == 0:
        raise InvalidParamsError(f"'edits' must be a non-empty list, for example [{_SHAPE}]")
    entries: list[object] = edits_param
    return [_parse_edit(index, entry) for index, entry in enumerate(entries)]


def _parse_edit(index: int, entry: object) -> TextEdit:
    if not isinstance(entry, dict):
        raise InvalidParamsError(f"Edit {index}: must be an object like {_SHAPE}")
    fields: dict[str, object] = entry
    old_text = fields.get("oldText")
    new_text = fields.get("newText")
    if not isinstance(old_text, str):
        raise InvalidParamsError(f"Edit {index}: missing 'oldText' string")
    if not old_text:
        raise InvalidParamsError(f"Edit {index}: 'oldText' must be non-empty")
    if not isinstance(new_text, str):
        raise InvalidParamsError(
            f"Edit {index}: 'newText' must be a string; only an empty one deletes the old text"
        )
    return TextEdit(old_text, new_text, flag_param(fields, "replaceAll", prefix=f"Edit {index}: "))
