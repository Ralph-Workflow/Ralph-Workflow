from __future__ import annotations

import hashlib
import os
from stat import S_ISLNK, S_ISREG
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.git._own_repository import folder_with_git
from ralph.git.agent_state import WITHOUT_AGENT_STATE
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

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
_MOST_BYTES: Final = 64 * 1024 * 1024
_HEAD: Final = "# branch.oid "
_FIELDS_BEFORE_PATH: Final = {"1": 8, "?": 1}
_BLOB_IN_HEAD: Final = 6
_REPOSITORY_INSIDE: Final = "S"
_LENGTH_OF_SHA1: Final = 40


class ProjectStatus(NamedTuple):
    top: Path
    text: str


def status_of_project(root: Path) -> ProjectStatus | None:
    try:
        status = run_git(_STATUS, cwd=root, label="git-capture-state", options=_STATUS_OPTIONS)
    except GIT_CALL_FAILURES:
        return None
    top = folder_with_git(root)
    return None if status.returncode or top is None else ProjectStatus(top, status.stdout)


def pictured_project(root: Path) -> str:
    status = status_of_project(root)
    if status is None:
        return ""
    entries = [entry for entry in status.text.split("\0") if entry]
    head = next((entry.removeprefix(_HEAD) for entry in entries if entry.startswith(_HEAD)), "")
    in_head: dict[str, str] = {}
    for entry in entries:
        if entry.startswith("#"):
            continue
        before_path = _FIELDS_BEFORE_PATH.get(entry[0])
        if before_path is None:
            return ""
        fields = entry.split(" ", before_path)
        path = fields[-1]
        if path.endswith("/") or (entry[0] == "1" and fields[2].startswith(_REPOSITORY_INSIDE)):
            return ""
        in_head[path] = fields[_BLOB_IN_HEAD] if entry[0] == "1" else in_head.get(path, "")
    try:
        found = _blobs(status.top, sorted(in_head), len(head))
    except OSError:
        return ""
    if found is None:
        return ""
    changed = [f"{path}\0{blob}" for path, blob in found.items() if blob != in_head[path]]
    digest = hashlib.sha256("\0".join(changed).encode("utf-8", "surrogateescape"))
    return f"{head} {digest.hexdigest()}"


def _blobs(top: Path, paths: Sequence[str], length_of_ids: int) -> dict[str, str] | None:
    found: dict[str, str] = {}
    left = _MOST_BYTES
    for path in paths:
        try:
            content = _content(top / path, left)
        except FileNotFoundError:
            found[path] = "gone"
            continue
        if content is None:
            return None
        left -= len(content)
        found[path] = _blob(content, length_of_ids)
    return found


def _content(path: Path, most: int) -> bytes | None:
    found = path.lstat()
    if S_ISLNK(found.st_mode):
        return os.fsencode(path.readlink())
    if not S_ISREG(found.st_mode) or found.st_size > most:
        return None
    return DEFAULT_FILE_BACKEND.read_bytes(path)


def _blob(content: bytes, length_of_ids: int) -> str:
    kind = "sha1" if length_of_ids == _LENGTH_OF_SHA1 else "sha256"
    blob = b"blob %d\0" % len(content) + content
    return hashlib.new(kind, blob, usedforsecurity=False).hexdigest()


def surely_differ(one: str, other: str) -> bool | None:
    if one and one == other:
        return False
    head, _, _ = one.partition(" ")
    return True if head and head == other.partition(" ")[0] else None


__all__ = ["ProjectStatus", "pictured_project", "status_of_project", "surely_differ"]
