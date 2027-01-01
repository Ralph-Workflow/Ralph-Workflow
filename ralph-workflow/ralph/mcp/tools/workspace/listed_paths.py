from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.git.git_file_list import paths_git_ignores
from ralph.git.git_operation_error import GitOperationError
from ralph.mcp.tools.workspace.searchable_files import GIT_TIMEOUT_SECONDS, files_to_search
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.workspace import Workspace

UNREADABLE_FOLDER: Final = "could not be read"
_IGNORED_FOLDER: Final = "ignored, not listed"
_UNKNOWN_FOLDER: Final = "not in git's list, not listed"
_LINKED_FOLDER: Final = "link to a folder, not listed"
_NAMED_FILES: Final = 5


class ListedPaths(NamedTuple):
    files: frozenset[str]
    folders: frozenset[str]
    ignored: frozenset[str] | None

    def leaves_out(self, path: str) -> bool:
        if path in self.files or path in self.folders:
            return False
        return self.ignored is None or path in self.ignored


def paths_to_list(workspace: Workspace, base: str) -> tuple[ListedPaths | None, str | None]:
    found = files_to_search(workspace, base)
    if found.paths is None:
        return None, found.note
    folders: set[str] = set()
    for file in found.paths:
        for folder in PurePosixPath(file).parents:
            if str(folder) in folders:
                break
            folders.add(str(folder))
    return ListedPaths(found.paths, frozenset(folders), _ignored_below(workspace, base)), None


def paths_to_list_in_repository(
    workspace: Workspace, folder: str, listed: ListedPaths
) -> ListedPaths:
    return listed._replace(ignored=_ignored_below(workspace, folder))


def _ignored_below(workspace: Workspace, base: str) -> frozenset[str] | None:
    if not isinstance(workspace, FsWorkspace):
        return None
    folder = PurePosixPath(base)
    try:
        ignored = paths_git_ignores(workspace.root / folder, timeout_s=GIT_TIMEOUT_SECONDS)
    except (GitOperationError, OSError):
        return None
    return frozenset(str(folder / path) for path in ignored)


def why_not_listed(workspace: Workspace, folder: str, listed: ListedPaths) -> str:
    if isinstance(workspace, FsWorkspace) and (workspace.root / folder).is_symlink():
        return _LINKED_FOLDER
    if not listed.leaves_out(folder):
        return ""
    return _UNKNOWN_FOLDER if listed.ignored is None else _IGNORED_FOLDER


def left_out_files(names: Sequence[str], listed: ListedPaths) -> str:
    what = "files not in git's list" if listed.ignored is None else "ignored files, not listed"
    more = len(names) - _NAMED_FILES
    named = ", ".join(names[:_NAMED_FILES])
    return f"{what}: {named}{f' and {more} more' if more > 0 else ''}"


__all__ = [
    "UNREADABLE_FOLDER",
    "ListedPaths",
    "left_out_files",
    "paths_to_list",
    "paths_to_list_in_repository",
    "why_not_listed",
]
