from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from ralph.mcp.tools.workspace._path_patterns import match_glob
from ralph.mcp.tools.workspace._utils import join_path, list_dir_entries, normalize_relative_path
from ralph.mcp.tools.workspace.folder_entries import (
    entries_below_start,
    entries_of_start,
    require_folder,
)
from ralph.mcp.tools.workspace.listed_paths import (
    left_out_files,
    paths_to_list,
    why_not_listed,
)
from ralph.workspace.skip import RECURSIVE_SKIP_DIRECTORY_NAMES

if TYPE_CHECKING:
    from collections.abc import Collection

    from ralph.mcp.tools.workspace.listed_paths import ListedPaths
    from ralph.workspace import Workspace

_RECURSIVE_MAX_ENTRIES = 10_000
_RECURSIVE_MAX_DEPTH = 50
_TRUNCATION_NOTE = (
    "  ... (truncated: recursive walk exceeded "
    f"{_RECURSIVE_MAX_ENTRIES} entries / {_RECURSIVE_MAX_DEPTH} levels)\n"
)


def _note_truncation(output: list[str]) -> None:
    if not output or output[-1] != _TRUNCATION_NOTE:
        output.append(_TRUNCATION_NOTE)


def list_dir_flat(workspace: Workspace, path: str) -> str:
    normalized = normalize_relative_path(path)
    entries = entries_of_start(workspace, path)
    output = f"Directory: {path}\n"
    for entry in sorted(entries):
        entry_path = join_path(normalized, entry)
        entry_type = "[DIR]" if workspace.is_dir(entry_path) else "[FILE]"
        output += f"  {entry_type} {entry_path}\n"
    return output


def _should_recurse_into_directory(workspace: Workspace, entry_path: str) -> bool:
    entry_name = PurePosixPath(entry_path).name
    if entry_name in RECURSIVE_SKIP_DIRECTORY_NAMES:
        return False
    return not workspace.exists(join_path(entry_path, ".git"))


def _append_dir_entry(
    workspace: Workspace,
    entry_path: str,
    output: list[str],
    depth: int,
    listed: ListedPaths | None,
) -> None:
    indent = "  " * depth
    if not workspace.is_dir(entry_path):
        output.append(f"{indent}[FILE] {entry_path}\n")
        return
    recurse = _should_recurse_into_directory(workspace, entry_path)
    reason = why_not_listed(workspace, entry_path, listed) if recurse and listed else ""
    output.append(f"{indent}[DIR] {entry_path}{f' ({reason})' if reason else ''}\n")
    if recurse and not reason:
        _walk_directory_recursive(workspace, entry_path, output, depth + 1, listed)


def _walk_directory_recursive(
    workspace: Workspace,
    path: str,
    output: list[str],
    depth: int,
    listed: ListedPaths | None,
) -> None:
    if depth > _RECURSIVE_MAX_DEPTH or len(output) >= _RECURSIVE_MAX_ENTRIES:
        _note_truncation(output)
        return
    entries, reason = (
        entries_below_start(workspace, path)
        if depth
        else (entries_of_start(workspace, path or "."), "")
    )
    if reason:
        output.append(f"{'  ' * depth}({reason})\n")
        return
    left_out: list[str] = []
    for entry in sorted(entries):
        if len(output) >= _RECURSIVE_MAX_ENTRIES:
            _note_truncation(output)
            return
        entry_path = join_path(path, entry)
        if listed and listed.leaves_out(entry_path) and not workspace.is_dir(entry_path):
            left_out.append(entry)
            continue
        _append_dir_entry(workspace, entry_path, output, depth, listed)
    if listed and left_out:
        output.append(f"{'  ' * depth}({left_out_files(left_out, listed)})\n")


def _list_dir_recursive_output(workspace: Workspace, path: str) -> str:
    normalized = normalize_relative_path(path)
    output_lines: list[str] = [f"Directory (recursive): {path}\n"]
    require_folder(workspace, path)
    listed, note = paths_to_list(workspace, normalized)
    _walk_directory_recursive(workspace, normalized, output_lines, 0, listed)
    if note:
        output_lines.append(f"({note})\n")
    return "".join(output_lines)


def _collect_files_recursive(workspace: Workspace, base_path: str) -> list[str]:
    results: list[str] = []
    _collect_files_recursive_bounded(workspace, base_path, results, 0)
    return results


def _collect_files_recursive_bounded(
    workspace: Workspace,
    base_path: str,
    results: list[str],
    depth: int,
) -> None:
    if depth > _RECURSIVE_MAX_DEPTH or len(results) >= _RECURSIVE_MAX_ENTRIES:
        return
    entries = list_dir_entries(workspace, base_path)
    for entry in sorted(entries):
        if len(results) >= _RECURSIVE_MAX_ENTRIES:
            return
        entry_path = join_path(base_path, entry)
        if workspace.is_dir(entry_path):
            if _should_recurse_into_directory(workspace, entry_path):
                _collect_files_recursive_bounded(workspace, entry_path, results, depth + 1)
        elif workspace.is_file(entry_path):
            results.append(entry_path)


def _all_files(workspace: Workspace, base_path: str) -> Collection[str]:
    try:
        return workspace.iter_files(base_path)
    except (OSError, RuntimeError, ValueError, AttributeError, NotImplementedError):
        return _collect_files_recursive(workspace, base_path)


def _collect_matching_files(
    workspace: Workspace,
    base_path: str,
    pattern: str,
    exclude: list[str],
    *,
    known_files: Collection[str] | None = None,
) -> list[str]:
    matches: list[str] = []
    for file_path in _all_files(workspace, base_path) if known_files is None else known_files:
        if not match_glob(file_path, pattern):
            continue
        if any(match_glob(file_path, ex) for ex in exclude):
            continue
        matches.append(file_path)

    return sorted(matches)
