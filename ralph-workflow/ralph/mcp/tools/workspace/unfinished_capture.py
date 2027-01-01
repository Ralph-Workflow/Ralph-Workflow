from __future__ import annotations

import hashlib
import os
import re
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.git.agent_state import WITHOUT_AGENT_STATE
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.subprocess_runner import GitRunOptions, run_git

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.tools.workspace._media_capture import MediaCaptureCellResult

_STATUS: Final = (
    "status",
    "--porcelain=v2",
    "--branch",
    "-z",
    "--no-renames",
    "--untracked-files=all",
    *WITHOUT_AGENT_STATE,
)
_STATUS_OPTIONS: Final = GitRunOptions(text=False, undecodable="surrogateescape", timeout=5.0)
_CHANGED_REPOSITORY_INSIDE: Final = re.compile(r"[1u] \S+ S(?!\.\.\.)")
_NEW_REPOSITORY_INSIDE: Final = re.compile(r"\? .*/", re.DOTALL)
_FIELDS_BEFORE_PATH: Final = {"1": 8, "u": 10, "?": 1}


class UnfinishedCapture(NamedTuple):
    state: str
    finished: tuple[MediaCaptureCellResult, ...]
    failed: frozenset[str]


def project_state(root: Path, *declared: str) -> str | None:
    try:
        status = run_git(_STATUS, cwd=root, label="git-capture-state", options=_STATUS_OPTIONS)
    except GIT_CALL_FAILURES:
        return None
    if status.returncode != 0:
        return None
    digest = hashlib.sha256("\0".join(declared).encode())
    digest.update(os.fsencode(status.stdout))
    for entry in status.stdout.split("\0"):
        if _CHANGED_REPOSITORY_INSIDE.match(entry) or _NEW_REPOSITORY_INSIDE.fullmatch(entry):
            return None
        fields = _FIELDS_BEFORE_PATH.get(entry[:1])
        if fields is not None:
            path = entry.split(" ", fields)[-1]
            digest.update(f"\0{_stamp(root / path)}".encode())
    return digest.hexdigest()


def _stamp(path: Path) -> str:
    try:
        found = path.lstat()
    except OSError:
        return "gone"
    return f"{found.st_ino}:{found.st_size}:{found.st_mtime_ns}:{found.st_ctime_ns}"


__all__ = ["UnfinishedCapture", "project_state"]
