from __future__ import annotations

import hashlib
import os
import re
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.mcp.multimodal.pictured_project import status_of_project

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.tools.workspace._media_capture import MediaCaptureCellResult

_CHANGED_REPOSITORY_INSIDE: Final = re.compile(r"[1u] \S+ S(?!\.\.\.)")
_NEW_REPOSITORY_INSIDE: Final = re.compile(r"\? .*/", re.DOTALL)
_FIELDS_BEFORE_PATH: Final = {"1": 8, "u": 10, "?": 1}


class UnfinishedCapture(NamedTuple):
    state: str
    finished: tuple[MediaCaptureCellResult, ...]
    failed: frozenset[str]


def project_state(root: Path, *declared: str) -> str | None:
    status = status_of_project(root)
    if status is None:
        return None
    digest = hashlib.sha256("\0".join(declared).encode())
    digest.update(os.fsencode(status.text))
    for entry in status.text.split("\0"):
        if _CHANGED_REPOSITORY_INSIDE.match(entry) or _NEW_REPOSITORY_INSIDE.fullmatch(entry):
            return None
        fields = _FIELDS_BEFORE_PATH.get(entry[:1])
        if fields is not None:
            path = entry.split(" ", fields)[-1]
            digest.update(f"\0{_stamp(status.top / path)}".encode())
    return digest.hexdigest()


def _stamp(path: Path) -> str:
    try:
        found = path.lstat()
    except OSError:
        return "gone"
    return f"{found.st_ino}:{found.st_size}:{found.st_mtime_ns}:{found.st_ctime_ns}"


__all__ = ["UnfinishedCapture", "project_state"]
