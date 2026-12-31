from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph._typed_attrs import read_attr
from ralph.mcp.explore.index_guard import index_is_built, request_index_build
from ralph.mcp.explore.structure import detect_language
from ralph.mcp.tools._git_execution_error import ExecutionError
from ralph.mcp.tools.client_tool_names import (
    connected_client_prefix,
    name_tools_for_connected_client,
)
from ralph.mcp.tools.git_read import run_git_command_lenient
from ralph.mcp.tools.names import GREP_FILES_TOOL
from ralph.mcp.tools.workspace._changed_paths import ChangedPaths
from ralph.mcp.tools.workspace._content_query import ContentQuery
from ralph.mcp.tools.workspace._content_search import find_rg, search_content
from ralph.mcp.tools.workspace._found_line import FoundLine
from ralph.mcp.tools.workspace._search_timed_out_error import SearchTimedOutError
from ralph.mcp.tools.workspace._unsearched import Unsearched

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from ralph.mcp.explore.dirty_paths import ExploreStoreLike
    from ralph.workspace import Workspace

INDEX_NOT_BUILT: Final[str] = "index_not_built"
SYMBOL_COVERAGE: Final[str] = "The index knows symbols of Python and Markdown files only."
_TEXT_SEARCH_SECONDS: Final[float] = 10.0
_MAX_FILE_BYTES: Final[int] = 1_000_000
_NAMED_UNSEARCHED: Final[int] = 3
_DEFINITION_WORDS: Final[str] = (
    "def|class|function|func|fn|fun|const|let|var|val|type|interface|struct|enum|trait|module"
)


class SymbolFiles(NamedTuple):
    paths: frozenset[str]
    note: str | None
    advice: str | None


class _Naming(NamedTuple):
    paths: frozenset[str]
    unsearched: tuple[Unsearched, ...]


def definition_search(symbol: str) -> str:
    name = re.escape(_last_name(symbol))
    arguments: dict[str, str] = {"pattern": rf"\b({_DEFINITION_WORDS})\s+{name}\b"}
    call = json.dumps(arguments)
    grep_files = GREP_FILES_TOOL.with_prefix(tool_name_prefix=connected_client_prefix())
    return f"To find the definition, call {grep_files} with {call}."


def missing_symbol_advice(store: ExploreStoreLike, symbol: str) -> tuple[str, str]:
    if not index_is_built(store):
        request_index_build(store)
        return INDEX_NOT_BUILT, f"The index is being built. {definition_search(symbol)}"
    return "no_matching_symbol", f"{SYMBOL_COVERAGE} {definition_search(symbol)}"


def files_with_symbol(
    workspace: Workspace,
    directory: str,
    symbol: str,
    store: ExploreStoreLike | None,
    candidates: Sequence[str],
) -> SymbolFiles:
    defined: frozenset[str] = frozenset()
    changed: frozenset[str] = frozenset()
    note = "no_explore_index_handle"
    if store is not None and not index_is_built(store):
        request_index_build(store)
        note = INDEX_NOT_BUILT
    elif store is not None:
        qualified = "." in symbol or "::" in symbol
        rows = (
            store.find_symbols(qualified_name=symbol)
            if qualified
            else store.find_symbols(name=symbol)
        )
        changed = frozenset(store.peek_dirty_paths())
        defined = frozenset(row.path for row in rows if row.path and row.path not in changed)
        if defined and not changed:
            return SymbolFiles(defined, None, None)
        note = "index_stale" if defined else "no_matching_symbol"
    found = _files_naming(workspace, directory, symbol, candidates)
    advice = definition_search(symbol)
    if found is None:
        return SymbolFiles(
            defined,
            note,
            f"The search for the name did not finish, so files may be missing. {advice}",
        )
    not_searched = _not_searched_note(found.unsearched)
    if defined:
        return SymbolFiles(defined | (found.paths & changed), note, not_searched or None)
    if not found.paths:
        absent = f"None of the searched files contains {symbol!r}."
        return SymbolFiles(found.paths, note, f"{absent} {not_searched}".strip())
    explained = (
        "matches are the files that contain the name; the index does not show which one "
        f"defines it. {advice} {not_searched}"
    )
    return SymbolFiles(found.paths, note, explained.strip())


def _not_searched_note(unsearched: Sequence[Unsearched]) -> str:
    if not unsearched:
        return ""
    count = len(unsearched)
    named = ", ".join(f"{path} ({reason})" for path, reason in unsearched[:_NAMED_UNSEARCHED])
    more = f" and {count - _NAMED_UNSEARCHED} more" if count > _NAMED_UNSEARCHED else ""
    subject = "1 file was" if count == 1 else f"{count} files were"
    return f"{subject} not searched and may contain it: {named}{more}."


def _last_name(symbol: str) -> str:
    return re.split(r"::|\.", symbol)[-1] or symbol


def _files_naming(
    workspace: Workspace, directory: str, symbol: str, candidates: Sequence[str]
) -> _Naming | None:
    root = read_attr(workspace, "root", None)
    if not isinstance(root, Path):
        return None
    root = root.resolve()
    asked = frozenset(candidates)
    skipped = [
        Unsearched(path, f"over {_MAX_FILE_BYTES} bytes")
        for path in candidates
        if _is_too_large(root / path)
    ]
    failed: dict[str, Unsearched] = {}
    for include_ignored in (False, True):
        query = ContentQuery(
            pattern=_last_name(symbol),
            is_regex=False,
            case_sensitive=True,
            whole_word=True,
            include_ignored=include_ignored,
            context_before=0,
            context_after=0,
            max_file_bytes=_MAX_FILE_BYTES,
        )
        results = search_content(
            query,
            root,
            root / directory,
            find_rg=find_rg,
            timeout_s=_TEXT_SEARCH_SECONDS,
            enough=threading.Event(),
        )
        paths: set[str] = set()
        try:
            for found in results:
                if isinstance(found, FoundLine):
                    paths.add(found.path)
                elif found.path in asked or (root / found.path).is_dir():
                    failed[found.path] = found
        except SearchTimedOutError:
            return None
        if not paths.isdisjoint(asked):
            break
    return _Naming(frozenset(paths), (*skipped, *failed.values()))


def _is_too_large(path: Path) -> bool:
    try:
        return path.stat().st_size > _MAX_FILE_BYTES
    except OSError:
        return False


def changed_paths(workspace: Workspace, store: ExploreStoreLike | None) -> ChangedPaths:
    recorded = frozenset() if store is None else frozenset(store.peek_dirty_paths())
    in_git = _git_changed_paths(workspace)
    if in_git is None:
        return ChangedPaths(recorded, "git_status_unavailable")
    return ChangedPaths(recorded | in_git, "live_git_status")


def _git_changed_paths(workspace: Workspace) -> frozenset[str] | None:
    root = read_attr(workspace, "root", None)
    if not isinstance(root, Path):
        return None
    try:
        prefix_result = run_git_command_lenient(None, ["rev-parse", "--show-prefix"], cwd=root)
        status = run_git_command_lenient(
            None, ["status", "--porcelain", "-z", "--untracked-files=all", "--", "."], cwd=root
        )
    except ExecutionError:
        return None
    if prefix_result.returncode != 0 or status.returncode != 0:
        return None
    prefix = os.fsdecode(prefix_result.stdout).rstrip("\n")
    fields = iter(os.fsdecode(status.stdout).split("\0"))
    changed: set[str] = set()
    for entry in fields:
        if not entry:
            continue
        if entry[0] in "RC":
            next(fields, None)
        changed.add(entry[3:].removeprefix(prefix))
    return frozenset(changed)


def paths_with_known_symbols(store: ExploreStoreLike) -> frozenset[str]:
    if not index_is_built(store):
        request_index_build(store)
        return frozenset()
    changed = frozenset(store.peek_dirty_paths())
    return frozenset(
        path
        for path in store.file_paths()
        if path not in changed and detect_language(path) is not None
    )


def symbols_note(
    store: ExploreStoreLike, shown: Iterable[str], known: frozenset[str]
) -> str | None:
    if known.issuperset(shown):
        return None
    reason = (
        SYMBOL_COVERAGE
        if index_is_built(store)
        else "The index is being built, so symbols are not known yet."
    )
    return name_tools_for_connected_client(
        f"null means not known, not zero. {reason} Use read_file or grep_files for those files."
    )
