from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

from ralph.mcp.tools.client_tool_names import client_tool_name
from ralph.mcp.tools.names import DIRECTORY_TREE_TOOL, SEARCH_FILES_TOOL
from ralph.mcp.tools.workspace._path_patterns import match_glob
from ralph.mcp.tools.workspace._utils import join_path, normalize_relative_path
from ralph.mcp.tools.workspace.folder_entries import (
    entries_below_start,
    entries_of_start,
    require_folder,
)
from ralph.mcp.tools.workspace.listed_paths import (
    left_out_files,
    paths_to_list,
    paths_to_list_in_repository,
    why_not_listed,
)
from ralph.workspace.skip import RECURSIVE_SKIP_DIRECTORY_NAMES

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.mcp.tools.workspace.listed_paths import ListedPaths
    from ralph.workspace import Workspace

MAX_TREE_ENTRIES: Final = 1_000


def build_directory_tree(
    workspace: Workspace, path: str, max_depth: int | None, exclude_patterns: Sequence[str]
) -> dict[str, object]:
    require_folder(workspace, path, or_file=True)
    start = normalize_relative_path(path)
    listed, note = paths_to_list(workspace, start) if workspace.is_dir(start) else (None, None)
    tree = _node(workspace, path, 0, max_depth, exclude_patterns, listed)
    if not tree.get("children"):
        require_folder(workspace, path, or_file=True)
    if note:
        tree["note"] = note
    return tree


def _is_excluded(name: str, path: str, patterns: Sequence[str]) -> bool:
    return any(
        match_glob(name, pattern) or ("/" in pattern and match_glob(path, pattern))
        for pattern in patterns
    )


def _node(
    workspace: Workspace,
    path: str,
    depth: int,
    max_depth: int | None,
    exclude_patterns: Sequence[str],
    listed: ListedPaths | None,
) -> dict[str, object]:
    normalized = normalize_relative_path(path)
    name = normalized.split("/")[-1] if normalized else path
    if not workspace.is_dir(normalized):
        return {"name": name, "type": "file", "path": normalized}
    node: dict[str, object] = {"name": name, "type": "dir", "path": normalized, "children": []}
    if max_depth is not None and depth >= max_depth:
        return node
    entries, reason = (
        entries_below_start(workspace, normalized)
        if depth
        else (entries_of_start(workspace, path), "")
    )
    if reason:
        node["note"] = reason
        return node
    if listed and depth and ".git" in entries:
        listed = paths_to_list_in_repository(workspace, normalized, listed)
    children: list[dict[str, object]] = []
    left_out: list[str] = []
    for entry in sorted(entries):
        entry_path = join_path(normalized, entry)
        if entry in RECURSIVE_SKIP_DIRECTORY_NAMES or _is_excluded(
            entry, entry_path, exclude_patterns
        ):
            continue
        is_dir = workspace.is_dir(entry_path)
        if listed and is_dir and (reason := why_not_listed(workspace, entry_path, listed)):
            folder = {"name": entry, "type": "dir", "path": entry_path, "children": []}
            children.append({**folder, "note": reason})
        elif listed and not is_dir and listed.leaves_out(entry_path):
            left_out.append(entry)
        else:
            children.append(
                _node(workspace, entry_path, depth + 1, max_depth, exclude_patterns, listed)
            )
    node["children"] = children
    if listed and left_out:
        node["note"] = left_out_files(left_out, listed)
    return node


def shortened_tree(tree: dict[str, object], most: int = MAX_TREE_ENTRIES) -> dict[str, object]:
    entries = _children(tree)
    level = [tree]
    shown = 0
    while len(below := [child for folder in level for child in _children(folder)]) <= most - shown:
        if not below:
            return tree
        level, shown = below, shown + len(below)
    if level == [tree]:
        level = entries[:most]
        tree["children"] = level
        _add_note(tree, entries[most:])
    for folder in level:
        if left_out := _children(folder):
            folder["children"] = []
            _add_note(folder, left_out)
    tree["truncated"] = True
    tree["next_step"] = (
        f"The tree has more than {most} entries; a note says where entries are not listed. Call "
        f"{client_tool_name(DIRECTORY_TREE_TOOL)} with such a folder as path, or "
        f"{client_tool_name(SEARCH_FILES_TOOL)} with a pattern if one folder has too many."
    )
    return tree


def _add_note(folder: dict[str, object], left_out: list[dict[str, object]]) -> None:
    earlier = f"{folder['note']}; " if "note" in folder else ""
    folder["note"] = f"{earlier}{_count(left_out)} entries not listed"


def _children(node: dict[str, object]) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", node["children"]) if "children" in node else []


def _count(nodes: list[dict[str, object]]) -> int:
    return len(nodes) + sum(_count(_children(node)) for node in nodes)


__all__ = ["MAX_TREE_ENTRIES", "build_directory_tree", "shortened_tree"]
