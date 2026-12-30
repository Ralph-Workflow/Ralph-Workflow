from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.mcp.tools.invalid_params_error import InvalidParamsError

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

_LONGEST_NAME: Final[int] = 60
_MOST_NAMES: Final[int] = 12
_EDITS_EXAMPLE: Final[str] = '"edits": [{"oldText": "old", "newText": "new"}]}. newText "" deletes.'
_SOURCE_AND_DESTINATION: Final[str] = '{"src": "old.txt", "dest": "new.txt"}.'
_EXAMPLES: Final[dict[str, str]] = {
    "append_file": '{"path": "notes.txt", "content": "more text"}.',
    "copy_file": _SOURCE_AND_DESTINATION,
    "create_directory": '{"path": "folder"}.',
    "delete_path": '{"path": "old.txt"}.',
    "edit_file": f'{{"path": "file.txt", {_EDITS_EXAMPLE}',
    "move_file": _SOURCE_AND_DESTINATION,
    "ralph_edit_md_artifact": f'{{"artifact_type": "plan", {_EDITS_EXAMPLE}',
    "write_file": '{"path": "file.txt", "content": "whole text"}.',
}


def refuse_missing(
    tool: str,
    required: Collection[str],
    named: Mapping[str, object],
    given: Mapping[str, object],
    *,
    place: str = "",
) -> None:
    missing = [name for name in required if name not in named]
    if not missing or tool not in _EXAMPLES:
        return
    names = [f"{name} (null)" if given[name] is None else name for name in given]
    raise InvalidParamsError(
        f"{place or tool} lacks {', '.join(missing)}. Given: {shown_names(names) or 'nothing'}. "
        f"Example: {_EXAMPLES[tool]}"
    )


def shown_names(names: Collection[str]) -> str:
    shown = [
        name if len(name) <= _LONGEST_NAME else f"{name[:_LONGEST_NAME]!a}..."
        for name in list(names)[:_MOST_NAMES]
    ]
    left_out = len(names) - len(shown)
    return ", ".join([*shown, f"and {left_out} more"] if left_out else shown)


__all__ = ["refuse_missing", "shown_names"]
