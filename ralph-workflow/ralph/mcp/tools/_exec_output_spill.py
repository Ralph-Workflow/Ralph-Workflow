from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import time
from pathlib import Path
from typing import IO, TYPE_CHECKING

from ralph._typed_attrs import read_attr
from ralph.mcp.tools._cache_retention import prune_cache_files
from ralph.mcp.tools.client_tool_names import client_tool_name
from ralph.mcp.tools.coordination import ToolContent, ToolResult
from ralph.mcp.tools.names import EXEC_TOOL

if TYPE_CHECKING:
    from collections.abc import Mapping

INLINE_OUTPUT_LIMIT_BYTES = 1 * 1024 * 1024
SPILL_OUTPUT_LIMIT_BYTES = 10 * 1024 * 1024
SPILL_CACHE_MAX_TOTAL_BYTES = 64 * 1024 * 1024
SPILL_CACHE_MAX_FILES = 40
SPILL_CACHE_MAX_AGE_SECONDS = 24 * 60 * 60
PREVIEW_HEAD_CHARS = 8 * 1024
PREVIEW_TAIL_CHARS = 8 * 1024


def open_spill_file(spill_dir: Path | None) -> tuple[Path, IO[bytes]]:
    directory = spill_dir if spill_dir is not None else Path(tempfile.gettempdir())
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="ralph-exec-", suffix=".txt", dir=str(directory))
    with contextlib.suppress(OSError):
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    return Path(name), os.fdopen(fd, "wb")


def open_output_file(spill_dir: Path | None) -> tuple[Path, IO[bytes]]:
    path, spill_file = open_spill_file(spill_dir)
    _prune_spill_files(spill_dir, path)
    return path, spill_file


def _is_still_written(path: Path) -> bool:
    try:
        with path.open("rb") as spill_file:
            fcntl.flock(spill_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    return False


def _prune_spill_files(spill_dir: Path | None, newest: Path) -> None:
    if spill_dir is None:
        return
    prune_cache_files(
        spill_dir.glob("ralph-exec-*.txt"),
        max_total_bytes=SPILL_CACHE_MAX_TOTAL_BYTES,
        max_files=SPILL_CACHE_MAX_FILES,
        oldest_mtime=time.time() - SPILL_CACHE_MAX_AGE_SECONDS,
        keep_paths=(newest,),
        is_in_use=_is_still_written,
    )


def spill_output(text: str, spill_dir: Path | None) -> Path:
    path, spill_file = open_spill_file(spill_dir)
    try:
        with spill_file:
            spill_file.write(text.encode("utf-8", errors="replace"))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    _prune_spill_files(spill_dir, path)
    return path


def build_spill_preview(
    text: str, path: Path, total_bytes: int, *, truncated: bool, returncode: int = 0
) -> str:
    failure = f"Exit code {returncode}. " if returncode != 0 else ""
    head = text[:PREVIEW_HEAD_CHARS]
    tail = text[-PREVIEW_TAIL_CHARS:]
    where = (
        f"Output was cut: only the last {total_bytes} bytes were kept; the earlier output is "
        f"missing. Kept output written to: {path}"
        if truncated
        else f"Output was {total_bytes} bytes — too large to inline. Full output written to: {path}"
    )
    return (
        f"{failure}{where}\n"
        f"Read it with the read tools or `{client_tool_name(EXEC_TOOL)}`, "
        f"e.g. `sed -n '1,200p' {path}`.\n\n"
        f"--- HEAD (first {PREVIEW_HEAD_CHARS} chars) ---\n{head}\n"
        f"--- TAIL (last {PREVIEW_TAIL_CHARS} chars) ---\n{tail}"
    )


def _resource_id(spill: Path, exec_resource_resolver: object | None) -> str:
    register_method: object = read_attr(exec_resource_resolver, "register", None)
    if not callable(register_method):
        return f"ralph://exec/{spill.name}"
    registered: object = register_method(spill)
    return registered if isinstance(registered, str) else f"ralph://exec/{spill.name}"


def _saved_output_result(
    text: str,
    output: Mapping[str, object],
    *,
    returncode: int,
    is_error: bool,
    summary: bool,
    exec_resource_resolver: object | None,
) -> ToolResult:
    if not summary:
        return ToolResult(content=[ToolContent.text_content(text)], is_error=is_error)

    def resource_id(path: object) -> str | None:
        return _resource_id(Path(path), exec_resource_resolver) if isinstance(path, str) else None

    payload = {
        "format": "summary",
        "returncode": returncode,
        "is_error": is_error,
        "stdout_bytes": output["stdout_bytes"],
        "stderr_bytes": output["stderr_bytes"],
        "truncated": True,
        "stdout_resource_id": resource_id(output["stdout_spill_path"]),
        "stdout_spill_path": output["stdout_spill_path"],
        "stderr_resource_id": resource_id(output["stderr_spill_path"]),
        "stderr_spill_path": output["stderr_spill_path"],
        "preview": text,
    }
    return ToolResult(content=[ToolContent.json_content(payload)], is_error=is_error)


def format_or_spill(
    text: str,
    *,
    returncode: int,
    truncated: bool,
    spill_dir: Path | None,
    summary: bool = False,
    found_nothing: bool = False,
    stdout_text: str | None = None,
    stderr_text: str | None = None,
    exec_resource_resolver: object | None = None,
    job_output: Mapping[str, object] | None = None,
) -> ToolResult:
    is_error = returncode != 0 and not found_nothing
    if job_output is not None and truncated:
        return _saved_output_result(
            text,
            job_output,
            returncode=returncode,
            is_error=is_error,
            summary=summary,
            exec_resource_resolver=exec_resource_resolver,
        )
    encoded_len = len(text.encode("utf-8", errors="replace"))
    has_split_streams = stdout_text is not None or stderr_text is not None
    stdout_value = stdout_text if stdout_text is not None else text
    stderr_value = stderr_text if stderr_text is not None else ""
    stdout_encoded_len = len(stdout_value.encode("utf-8", errors="replace"))
    stderr_encoded_len = len(stderr_value.encode("utf-8", errors="replace"))

    def _register(spill: Path) -> str:
        return _resource_id(spill, exec_resource_resolver)

    if truncated or encoded_len > INLINE_OUTPUT_LIMIT_BYTES:
        spill_path = spill_output(text, spill_dir)
        preview = build_spill_preview(
            text,
            spill_path,
            encoded_len,
            truncated=truncated,
            returncode=returncode if is_error else 0,
        )
        if not summary:
            return ToolResult(content=[ToolContent.text_content(preview)], is_error=is_error)
        if has_split_streams:
            stdout_resource_id: str | None = None
            stdout_spill_path_v: str | None = None
            if stdout_value:
                stdout_spill = spill_output(stdout_value, spill_dir)
                stdout_resource_id = _register(stdout_spill)
                stdout_spill_path_v = str(stdout_spill)
            stderr_resource_id: str | None = None
            stderr_spill_path: str | None = None
            if stderr_value:
                stderr_spill = spill_output(stderr_value, spill_dir)
                stderr_resource_id = _register(stderr_spill)
                stderr_spill_path = str(stderr_spill)
        else:
            stdout_resource_id = _register(spill_path)
            stdout_spill_path_v = str(spill_path)
            stderr_resource_id = None
            stderr_spill_path = None
        payload = {
            "format": "summary",
            "returncode": returncode,
            "is_error": is_error,
            "stdout_bytes": stdout_encoded_len,
            "stderr_bytes": stderr_encoded_len,
            "truncated": truncated,
            "stdout_resource_id": stdout_resource_id,
            "stdout_spill_path": stdout_spill_path_v,
            "stderr_resource_id": stderr_resource_id,
            "stderr_spill_path": stderr_spill_path,
            "preview": preview,
        }

        return ToolResult(
            content=[ToolContent.text_content(json.dumps(payload))],
            is_error=is_error,
        )
    if not summary:
        return ToolResult(content=[ToolContent.text_content(text)], is_error=is_error)
    payload = {
        "format": "summary",
        "returncode": returncode,
        "is_error": is_error,
        "stdout_bytes": stdout_encoded_len,
        "stderr_bytes": stderr_encoded_len,
        "truncated": False,
        "stdout_resource_id": None,
        "stdout_spill_path": None,
        "stderr_resource_id": None,
        "stderr_spill_path": None,
        "stdout": stdout_value,
        "stderr": stderr_value,
    }

    return ToolResult(
        content=[ToolContent.text_content(json.dumps(payload))],
        is_error=is_error,
    )


__all__ = [
    "INLINE_OUTPUT_LIMIT_BYTES",
    "PREVIEW_HEAD_CHARS",
    "PREVIEW_TAIL_CHARS",
    "SPILL_CACHE_MAX_TOTAL_BYTES",
    "SPILL_OUTPUT_LIMIT_BYTES",
    "build_spill_preview",
    "format_or_spill",
    "open_output_file",
    "open_spill_file",
    "spill_output",
]
