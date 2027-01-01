from __future__ import annotations

import contextlib
from pathlib import PurePosixPath
from stat import S_ISDIR
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.git.git_file_list import files_git_does_not_ignore, git_ignores_folder
from ralph.git.git_operation_error import GitOperationError
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.skip import RECURSIVE_SKIP_DIRECTORY_NAMES

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ralph.workspace import Workspace

GIT_TIMEOUT_SECONDS: Final = 2.0
_IGNORED_WERE_LEFT_OUT: Final = (
    "Files excluded by .gitignore were not searched. Set include_ignored=true to search them too, "
    "or pass the ignored folder as path."
)


class SearchableFiles(NamedTuple):
    paths: frozenset[str] | None
    note_without_matches: str | None = None
    note: str | None = None


def files_to_search(workspace: Workspace, base: str) -> SearchableFiles:
    if not isinstance(workspace, FsWorkspace) or PurePosixPath(base).is_absolute():
        return SearchableFiles(None)
    root = workspace.root
    if not RECURSIVE_SKIP_DIRECTORY_NAMES.isdisjoint(PurePosixPath(base).parts):
        return SearchableFiles(None)
    if not any((folder / ".git").exists() for folder in (root, *root.resolve().parents)):
        return SearchableFiles(None)
    try:
        folder = "" if base in {"", "."} else str(PurePosixPath(base))
        if git_ignores_folder(root / folder, timeout_s=GIT_TIMEOUT_SECONDS):
            return SearchableFiles(None)
        paths = frozenset(_files_below(workspace, folder))
    except (GitOperationError, OSError) as exc:
        return SearchableFiles(None, note=f"Files excluded by .gitignore may be listed: {exc}")
    return SearchableFiles(paths, note_without_matches=_IGNORED_WERE_LEFT_OUT)


def _files_below(workspace: FsWorkspace, folder: str) -> Iterator[str]:
    root = workspace.root
    device = DEFAULT_FILE_BACKEND.stat(root / folder).st_dev
    listed = files_git_does_not_ignore(root / folder, timeout_s=GIT_TIMEOUT_SECONDS)
    for entry in listed.entries:
        path = f"{folder}/{entry}" if folder else entry
        if entry == ".":
            yield from workspace.iter_files(folder)
        elif RECURSIVE_SKIP_DIRECTORY_NAMES.isdisjoint(path.split("/")[:-1]):
            with contextlib.suppress(FileNotFoundError, NotADirectoryError):
                yield from _files_of_entry(workspace, path, device)


def _files_of_entry(workspace: FsWorkspace, path: str, device: int) -> Iterator[str]:
    on_disk = workspace.root / path
    if on_disk.is_symlink():
        if not (workspace.root / path).is_dir() and _stays_inside(workspace, path):
            yield path
        return
    found = DEFAULT_FILE_BACKEND.stat(on_disk)
    if S_ISDIR(found.st_mode):
        if found.st_dev == device:
            yield from _files_of_a_repository_inside(workspace, path)
    elif found.st_dev == device or DEFAULT_FILE_BACKEND.stat(on_disk.parent).st_dev == device:
        yield path


def _files_of_a_repository_inside(workspace: FsWorkspace, path: str) -> Iterator[str]:
    try:
        yield from tuple(_files_below(workspace, path))
    except (GitOperationError, OSError):
        yield from workspace.iter_files(path)


def _stays_inside(workspace: FsWorkspace, path: str) -> bool:
    try:
        workspace.absolute_path(path)
    except ValueError:
        return False
    return True


__all__ = ["GIT_TIMEOUT_SECONDS", "SearchableFiles", "files_to_search"]
