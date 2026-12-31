from __future__ import annotations

from difflib import get_close_matches
from typing import TYPE_CHECKING, Final

from ralph.mcp.tools.workspace._content_search import VCS_METADATA_NAMES

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.workspace import Workspace

_MAX_COMPARED_NAMES: Final[int] = 1000
_MAX_PATHS_WITH_SIMILAR_NAME: Final[int] = 3


def name_missing_paths(workspace: Workspace, root: Path, missing: dict[str, Path]) -> str:
    folders: dict[Path, list[str]] = {}
    named: list[str] = []
    for path, target in missing.items():
        similar = ""
        if len(named) < _MAX_PATHS_WITH_SIMILAR_NAME:
            if target.parent not in folders:
                folders[target.parent] = _names_in(workspace, target.parent)
            similar = _similar_path(root, path, target, folders[target.parent])
        named.append(f"{path!r} (similar: {similar!r})" if similar else repr(path))
    return ", ".join(named)


def _names_in(workspace: Workspace, folder: Path) -> list[str]:
    try:
        names = workspace.list_dir(str(folder))
    except (OSError, ValueError):
        return []
    return [name for name in names if name not in VCS_METADATA_NAMES][:_MAX_COMPARED_NAMES]


def _similar_path(root: Path, path: str, target: Path, names: list[str]) -> str:
    folder, slash, _ = path.rstrip("/").rpartition("/")
    for name in get_close_matches(target.name, names):
        shown = f"{folder}{slash}{name}"
        if _is_same_existing_path(root / shown, target.parent / name):
            return shown
    return ""


def _is_same_existing_path(shown: Path, found: Path) -> bool:
    try:
        return shown.exists() and shown.samefile(found)
    except OSError:
        return False


__all__ = ["name_missing_paths"]
