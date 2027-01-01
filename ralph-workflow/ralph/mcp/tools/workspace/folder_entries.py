from __future__ import annotations

import os
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import TYPE_CHECKING, Final

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.tools.client_tool_names import client_tool_name
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.names import READ_FILE_TOOL
from ralph.mcp.tools.tool_error import ToolError
from ralph.mcp.tools.workspace._utils import list_dir_entries, normalize_relative_path
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from ralph.workspace import Workspace

_UNREADABLE: Final = "could not be read"
_DELETED: Final = "was deleted while it was being listed"


def entries_of_start(workspace: Workspace, path: str) -> list[str]:
    require_folder(workspace, path)
    entries = list_dir_entries(workspace, normalize_relative_path(path))
    if not entries:
        require_folder(workspace, path)
    return entries


def entries_below_start(workspace: Workspace, folder: str) -> tuple[list[str], str]:
    try:
        entries = list_dir_entries(workspace, folder)
        gone = not entries and not workspace.is_dir(folder)
    except (ToolError, OSError, ValueError):
        return [], _UNREADABLE
    return entries, _DELETED if gone else ""


def require_folder(workspace: Workspace, path: str, *, or_file: bool = False) -> None:
    if not isinstance(workspace, FsWorkspace):
        return
    try:
        workspace.exists(path)
    except ValueError as exc:
        raise InvalidParamsError(str(exc)) from exc
    start = Path(os.path.normpath(workspace.root / path))
    try:
        mode = DEFAULT_FILE_BACKEND.stat(start).st_mode
    except (FileNotFoundError, NotADirectoryError):
        raise InvalidParamsError(_why_missing(workspace.root, path, start)) from None
    except OSError as exc:
        raise InvalidParamsError(f"Path {path!r} could not be read: {exc.strerror}.") from exc
    if S_ISDIR(mode) or or_file:
        return
    advice = f" Read it with {client_tool_name(READ_FILE_TOOL)}." if S_ISREG(mode) else ""
    raise InvalidParamsError(f"Path {path!r} is {'a file' if advice else 'not a folder'}.{advice}")


def _why_missing(root: Path, path: str, start: Path) -> str:
    if start.is_symlink():
        return f"Path {path!r} is a link to {str(start.readlink())!r}, which does not exist."
    above = next(parent for parent in start.parents if parent.exists())
    shown = str(above.relative_to(root)) if above.is_relative_to(root) else str(above)
    if not above.is_dir():
        return f"Path {path!r} does not exist: {shown!r} is a file, not a folder."
    return f"Path {path!r} does not exist. The nearest folder above it that does is {shown!r}."


__all__ = ["entries_below_start", "entries_of_start", "require_folder"]
