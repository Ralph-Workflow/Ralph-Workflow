from __future__ import annotations

from typing import Final

from ralph.mcp.tools.bridge._argument_spelling import spelling

_EDIT_SHAPE: Final[str] = (
    'Give every change in edits: [{"oldText": "old", "newText": "new", "replaceAll": false}].'
)
_WHOLE_COMMAND: Final[str] = "Write the whole command in command."
_FOR_ARGUMENT: Final[dict[tuple[str, str], str]] = {
    ("exec", "env"): "Set variables in the command: 'NAME=value command'.",
    ("exec", "timeout"): "Use timeout_ms, in milliseconds.",
    ("exec_wait", "maxruntimems"): "The job keeps the limit it was started with.",
    ("raw_exec", "timeout"): "Use timeout_ms, in milliseconds.",
    ("unsafe_exec", "timeout"): "Use timeout_ms, in milliseconds.",
}
_FOR_TOOL: Final[dict[str, str]] = {
    "declare_complete": "Put the whole text in summary.",
    "edit_file": _EDIT_SHAPE,
    "exec": _WHOLE_COMMAND,
    "git_diff": (
        "Use ref for a commit or 'A..B', path for files, staged for the index and args for flags "
        "such as '--stat'."
    ),
    "git_log": "Use count for the number of commits, ref for a commit or 'A..B', path for files.",
    "git_show": "Use ref 'COMMIT', with path for one file's change, or ref 'COMMIT:PATH'.",
    "git_status": "It covers the whole repository; for one file use git_diff with path.",
    "grep_files": (
        "Use path for the place, include for file globs and limit for the number of matches; for "
        "a range of lines use read_file."
    ),
    "list_directory": "Use path for the folder.",
    "ralph_edit_md_artifact": _EDIT_SHAPE,
    "ralph_submit_md_artifact": "Put the markdown text itself, with its title, in content.",
    "raw_exec": _WHOLE_COMMAND,
    "read_file": (
        "Use line_start and line_end for lines, both 1-based and inclusive; offset and limit "
        "count bytes."
    ),
    "read_multiple_files": (
        'For line ranges use items: [{"path": "a", "line_start": 1, "line_end": 9}].'
    ),
    "report_progress": "Use status for the state and note for the details.",
    "search_files": "Use pattern for the file name glob and path for the folder.",
    "unsafe_exec": _WHOLE_COMMAND,
    "write_file": "Use path and content.",
}


def advice_on_refused(tool: str, names: list[str]) -> list[str]:
    specific = advice_on_ignored(tool, names)
    general = _FOR_TOOL.get(tool)
    return specific if specific or general is None else [general]


def advice_on_ignored(tool: str, names: list[str]) -> list[str]:
    keys = [(tool, spelling(name)) for name in names]
    return sorted({_FOR_ARGUMENT[key] for key in keys if key in _FOR_ARGUMENT})


__all__ = ["advice_on_ignored", "advice_on_refused"]
