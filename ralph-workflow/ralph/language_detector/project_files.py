from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

from loguru import logger

from ralph.git.git_file_list import files_git_does_not_ignore
from ralph.git.git_operation_error import GitOperationError
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ralph.workspace.protocol import Workspace

_LISTING_SECONDS: Final = 10.0


class ProjectFiles(Protocol):
    def list_dir(self, path: str) -> list[str]: ...

    def is_dir(self, path: str) -> bool: ...

    def is_file(self, path: str) -> bool: ...

    def read(self, path: str) -> str: ...


def _listed_by_git(folder: Path) -> frozenset[str]:
    try:
        return files_git_does_not_ignore(folder, timeout_s=_LISTING_SECONDS).entries
    except GitOperationError as exc:
        logger.debug("Git cannot list the files below {} for project detection: {}", folder, exc)
        return frozenset()


class _FilesGitKnows:
    def __init__(self, workspace: FsWorkspace, entries: Iterable[str]) -> None:
        self._workspace = workspace
        self._root = Path(workspace.root)
        self._children: dict[str, set[str]] = {}
        self._add("", entries)

    def _add(self, folder: str, entries: Iterable[str]) -> None:
        for entry in entries:
            parent = folder
            for name in entry.split("/"):
                self._children.setdefault(parent, set()).add(name)
                parent = f"{parent}/{name}" if parent else name

    def list_dir(self, path: str) -> list[str]:
        if path not in self._children:
            self._children[path] = set()
            self._add(path, _listed_by_git(self._root / path))
        return sorted(self._children[path])

    def is_dir(self, path: str) -> bool:
        folder = self._root / path
        return folder.is_dir() and not folder.is_symlink()

    def is_file(self, path: str) -> bool:
        return self._workspace.is_file(path)

    def read(self, path: str) -> str:
        return self._workspace.read(path)


def files_to_look_at(workspace: Workspace) -> ProjectFiles:
    if not isinstance(workspace, FsWorkspace):
        return workspace
    entries = _listed_by_git(Path(workspace.root))
    return _FilesGitKnows(workspace, entries) if entries else workspace


__all__ = ["ProjectFiles", "files_to_look_at"]
