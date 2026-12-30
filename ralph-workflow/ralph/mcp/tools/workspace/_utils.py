from __future__ import annotations

import json
import posixpath
from collections.abc import Callable, Mapping, Sequence
from pathlib import PurePath, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

from ralph._typed_attrs import read_attr, read_callable_attr
from ralph.mcp.artifacts.policy_outcomes import is_policy_approved
from ralph.mcp.tools._text_param import optional_text_param
from ralph.mcp.tools.coordination import (
    CapabilityDeniedError,
    InvalidParamsError,
    ToolError,
)

if TYPE_CHECKING:
    from ralph.workspace import Workspace

WORKSPACE_READ_CAPABILITY = "WorkspaceRead"
WORKSPACE_WRITE_TRACKED_CAPABILITY = "WorkspaceWriteTracked"
WORKSPACE_WRITE_EPHEMERAL_CAPABILITY = "WorkspaceWriteEphemeral"
WORKSPACE_METADATA_READ_CAPABILITY = "WorkspaceMetadataRead"
WORKSPACE_EDIT_CAPABILITY = "WorkspaceEdit"
WORKSPACE_DELETE_CAPABILITY = "WorkspaceDelete"
MEDIA_READ_CAPABILITY = "media.read"
MEDIA_CAPTURE_CAPABILITY = "media.capture"

_SUPPORTED_IMAGE_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

_GREP_DEFAULT_LIMIT = 1000
_MAX_PATTERN_LENGTH = 1000
FULL_READ_DEFAULT_MAX_BYTES = 5_000_000


def required_string_param(params: dict[str, object], name: str) -> str:
    value = optional_text_param(params, name)
    if value is None:
        given = ", ".join(params) or "nothing"
        raise InvalidParamsError(
            f'Missing \'{name}\' parameter. Given: {given}. Example: {{"{name}": "..."}}'
        )
    return value


def search_path_param(params: dict[str, object]) -> str:
    return "." if params.get("path") is None else required_string_param(params, "path")


def reject_unknown_params(
    params: Mapping[str, object], tool_name: str, accepted: Sequence[str]
) -> None:
    unknown = [name for name in params if name not in accepted]
    if unknown:
        raise InvalidParamsError(
            f"{tool_name} does not accept: {', '.join(unknown)}. "
            f"Accepted arguments: {', '.join(accepted)}."
        )


def _tool_json(data: Mapping[str, object]) -> str:
    payload: dict[str, object] = dict(data)
    return json.dumps(payload)


def _tool_json_object(data: object) -> str:
    return json.dumps(data)


def _int_param(params: dict[str, object], name: str, default: int = 0) -> int:
    value = params.get(name, default)
    if isinstance(value, int):
        return value
    return int(str(value))


def _int_opt_param(params: dict[str, object], name: str) -> int | None:
    value = params.get(name)
    if value is None:
        return None
    if isinstance(value, int):
        return value
    return int(str(value))


def normalize_relative_path(path: str) -> str:
    normalized = str(PurePosixPath(path))
    if normalized in ("", "."):
        return ""
    return normalized


def join_path(base: str, entry: str) -> str:
    if not base:
        return normalize_relative_path(entry)
    return normalize_relative_path(str(PurePosixPath(base) / entry))


def list_dir_entries(workspace: Workspace, path: str) -> list[str]:
    try:
        return workspace.list_dir(path)
    except Exception as exc:
        raise ToolError(f"Failed to list directory '{path}': {exc}") from exc


def _parallel_worker_default() -> object:
    return False


def _edit_area_allow(_path: str) -> object:
    return True


def is_parallel_worker(session: object) -> bool:
    flag = read_attr(session, "is_parallel_worker", default=False)
    if not callable(flag):
        return bool(flag)
    typed_flag: Callable[[], object] = read_callable_attr(
        session, "is_parallel_worker", _parallel_worker_default
    )
    try:
        result: object = typed_flag()
        return bool(result)
    except TypeError:
        return False


def workspace_relative_path(workspace: Workspace, path: str) -> str:
    normalized = normalize_relative_path(path)
    root = read_attr(workspace, "root", None)
    if not isinstance(root, PurePath):
        return normalized
    base = PurePosixPath(root)
    candidate = PurePosixPath(posixpath.normpath(base / normalized))
    if not candidate.is_relative_to(base):
        return normalized
    return normalize_relative_path(str(candidate.relative_to(base)))


def check_edit_area_restriction(session: object, path: str) -> None:
    if not is_parallel_worker(session):
        return
    typed_checker: Callable[[str], object] = read_callable_attr(
        session, "check_edit_area", _edit_area_allow
    )
    outcome: object = typed_checker(path)
    if is_policy_approved(outcome):
        return
    raise CapabilityDeniedError(f"Write to '{path}' denied: edit area restriction")


def _write_file_to_workspace(workspace: Workspace, path: str, content: str) -> None:
    try:
        workspace.write(path, content)
    except Exception as exc:
        raise ToolError(f"Failed to write file '{path}': {exc}") from exc


def is_path_git_tracked(workspace: Workspace, path: str) -> bool:
    normalized = normalize_relative_path(path)
    if not normalized:
        return False
    try:
        exists = workspace.exists(normalized)
    except ValueError:
        return False
    if not exists:
        return False
    candidate = normalized.replace("\\", "/")
    return (
        ".agent/" not in candidate
        and "/target/" not in candidate
        and "node_modules/" not in candidate
    )


def infer_image_mime_type(path: str) -> str | None:
    suffix = PurePosixPath(path).suffix.lower()
    return _SUPPORTED_IMAGE_MIME_TYPES.get(suffix)


class _ReadSelector(NamedTuple):
    start: int | None
    end: int | None
    off: int | None
    lim: int | None
    head: int | None
    tail: int | None

    @classmethod
    def from_params(cls, params: dict[str, object]) -> _ReadSelector:

        def _n(v: int | None) -> int | None:
            return None if v == 0 else v

        return cls(
            start=_n(_int_opt_param(params, "line_start")),
            end=_n(_int_opt_param(params, "line_end")),
            off=_int_opt_param(params, "offset"),
            lim=_n(_int_opt_param(params, "limit")),
            head=_n(_int_opt_param(params, "head")),
            tail=_n(_int_opt_param(params, "tail")),
        )

    def is_active(self) -> bool:
        line_range = (self.start is not None) or (self.end is not None)
        byte_window = (self.off is not None and self.off > 0) or (self.lim is not None)
        return line_range or byte_window or (self.head is not None) or (self.tail is not None)
