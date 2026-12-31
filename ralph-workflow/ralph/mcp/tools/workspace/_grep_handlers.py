from __future__ import annotations

import threading
import time
from collections.abc import Generator
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from ralph._typed_attrs import read_attr
from ralph.checked_accessors import as_object_list
from ralph.mcp.tools._exec_stringified_argv import list_written_as_text
from ralph.mcp.tools.coordination import (
    CoordinationSessionLike,
    InvalidParamsError,
    ToolContent,
    ToolResult,
    require_capability,
)
from ralph.mcp.tools.workspace._content_query import ContentQuery
from ralph.mcp.tools.workspace._content_search import (
    SEARCH_TIMEOUT_SECONDS,
    VCS_METADATA_NAMES,
    FindRg,
    find_rg,
    search_content,
)
from ralph.mcp.tools.workspace._missing_paths import name_missing_paths
from ralph.mcp.tools.workspace._path_patterns import match_glob, path_patterns_param
from ralph.mcp.tools.workspace._search_timed_out_error import SearchTimedOutError
from ralph.mcp.tools.workspace._unsearched import Unsearched
from ralph.mcp.tools.workspace._utils import (
    _GREP_DEFAULT_LIMIT,
    _MAX_PATTERN_LENGTH,
    WORKSPACE_READ_CAPABILITY,
    _int_param,
    reject_unknown_params,
    required_string_param,
)
from ralph.workspace.fs import allowed_roots_hint

if TYPE_CHECKING:
    from ralph.mcp.tools.workspace._found_line import FoundLine
    from ralph.mcp.tools.workspace._search_output import SearchResult
    from ralph.workspace import Workspace

_GREP_PARAMS = (
    "pattern",
    "path",
    "regex",
    "case_sensitive",
    "whole_word",
    "include",
    "exclude",
    "include_ignored",
    "context_before",
    "context_after",
    "limit",
    "max_file_bytes",
)
_DEFAULT_MAX_FILE_BYTES = 5_000_000
_MAX_SHOWN_LINE_CHARS = 500
_SHOWN_BEFORE_MATCH_CHARS = 100
_MAX_NAMED_UNSEARCHED_FILES = 3
_NARROWING_ADVICE = "Narrow the search with path, include or a more specific pattern"


class _Outcome(NamedTuple):
    lines: list[FoundLine]
    match_count: int
    unsearched: list[Unsearched]
    truncated: bool
    timed_out: bool


def handle_grep_files(
    session: CoordinationSessionLike,
    workspace: Workspace,
    params: dict[str, object],
    *,
    find_rg: FindRg = find_rg,
    timeout_s: float = SEARCH_TIMEOUT_SECONDS,
) -> ToolResult:
    require_capability(session, WORKSPACE_READ_CAPABILITY, "Content search")
    reject_unknown_params(params, "grep_files", _GREP_PARAMS)
    query = _query_from_params(params)
    limit = _bounded_int_param(params, "limit", _GREP_DEFAULT_LIMIT, minimum=1)
    root = _workspace_root(workspace)
    allowed = [root, *map(Path, workspace.allowed_roots())]
    named = {path: _resolve_target(allowed, path) for path in _paths_param(params)}
    targets, missing = _existing_and_missing(workspace, root, named)
    enough = threading.Event()
    outcome = _collect(
        _search_targets(query, root, targets, find_rg=find_rg, timeout_s=timeout_s, enough=enough),
        root,
        enough,
        limit=limit,
        include=path_patterns_param(params, "include"),
        exclude=path_patterns_param(params, "exclude"),
    )
    text = _render(outcome, query, limit, timeout_s, searched_all=not missing)
    if missing:
        text = f"NOT SEARCHED, these paths do not exist: {missing}\n{text}"
    return ToolResult(
        content=[ToolContent.text_content(text)],
        is_error=False,
    )


def _query_from_params(params: dict[str, object]) -> ContentQuery:
    pattern = required_string_param(params, "pattern")
    if not pattern:
        raise InvalidParamsError("The pattern is empty")
    if "\0" in pattern:
        raise InvalidParamsError("The pattern contains a NUL character")
    if len(pattern) > _MAX_PATTERN_LENGTH:
        raise InvalidParamsError(
            f"Pattern exceeds maximum length of {_MAX_PATTERN_LENGTH} characters"
        )
    return ContentQuery(
        pattern=pattern,
        is_regex=bool(params.get("regex", True)),
        case_sensitive=bool(params.get("case_sensitive", True)),
        whole_word=bool(params.get("whole_word", False)),
        include_ignored=bool(params.get("include_ignored", False)),
        context_before=_bounded_int_param(params, "context_before", 0, minimum=0),
        context_after=_bounded_int_param(params, "context_after", 0, minimum=0),
        max_file_bytes=_bounded_int_param(
            params, "max_file_bytes", _DEFAULT_MAX_FILE_BYTES, minimum=1
        ),
    )


def _bounded_int_param(params: dict[str, object], name: str, default: int, *, minimum: int) -> int:
    value = _int_param(params, name, default)
    if value < minimum:
        raise InvalidParamsError(f"'{name}' must be at least {minimum}, got {value}")
    return value


def _paths_param(params: dict[str, object]) -> list[str]:
    value = params.get("path")
    if value is None:
        return ["."]
    if isinstance(value, str):
        written = list_written_as_text(value.strip()) or []
        listed = [path for path in written if isinstance(path, str)]
        return listed if listed and len(listed) == len(written) else [value]
    given = as_object_list(value) if isinstance(value, list) else []
    paths = [path for path in given if isinstance(path, str)]
    if not paths or len(paths) < len(given):
        raise InvalidParamsError("'path' must be an existing file or directory, or a list of them")
    return paths


def _workspace_root(workspace: Workspace) -> Path:
    root = read_attr(workspace, "root", None)
    if not isinstance(root, Path):
        raise InvalidParamsError("Content search needs a workspace on disk")
    return root.resolve()


def _resolve_target(allowed_roots: list[Path], path: str) -> Path:
    try:
        target = (allowed_roots[0] / path).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise InvalidParamsError(f"Path {path!r} is not usable: {exc}") from exc
    base = next((allowed for allowed in allowed_roots if target.is_relative_to(allowed)), None)
    if base is None:
        raise InvalidParamsError(f"Path {path!r} is outside the workspace. {allowed_roots_hint()}")
    if not VCS_METADATA_NAMES.isdisjoint(target.relative_to(base).parts):
        raise InvalidParamsError(
            f"Path {path!r} is version-control metadata, which is not searched"
        )
    return target


def _existing_and_missing(
    workspace: Workspace, root: Path, named: dict[str, Path]
) -> tuple[list[Path], str]:
    missing = {path: target for path, target in named.items() if not target.exists()}
    existing = {path: target for path, target in named.items() if path not in missing}
    for path, target in existing.items():
        if not target.is_dir() and not target.is_file():
            raise InvalidParamsError(f"Path {path!r} is neither a file nor a directory")
    names = name_missing_paths(workspace, root, missing)
    if not existing:
        subject = f"Path {names} does" if len(missing) == 1 else f"Paths {names} do"
        raise InvalidParamsError(
            f"{subject} not exist. Pass one existing file or directory, or a list "
            "of them; use include to select files by glob."
        )
    return list(existing.values()), names


def _search_targets(
    query: ContentQuery,
    root: Path,
    targets: list[Path],
    *,
    find_rg: FindRg,
    timeout_s: float,
    enough: threading.Event,
) -> Generator[SearchResult]:
    deadline = time.monotonic() + timeout_s
    distinct = sorted(set(targets), key=targets.index)
    for target in distinct:
        if enough.is_set():
            return
        remaining_s = max(0.0, deadline - time.monotonic())
        results = search_content(
            query, root, target, find_rg=find_rg, timeout_s=remaining_s, enough=enough
        )
        inside = [other for other in distinct if other != target and other.is_relative_to(target)]
        with closing(results):
            yield from _outside(results, root, inside) if inside else results


def _outside(
    results: Generator[SearchResult], root: Path, searched_on_their_own: list[Path]
) -> Generator[SearchResult]:
    path: str | None = None
    is_outside = True
    for found in results:
        if found.path != path:
            path = found.path
            is_outside = not any(map((root / path).is_relative_to, searched_on_their_own))
        if is_outside:
            yield found


def _collect(
    results: Generator[SearchResult],
    root: Path,
    enough: threading.Event,
    *,
    limit: int,
    include: list[str],
    exclude: list[str],
) -> _Outcome:
    selected: dict[str, bool] = {}
    lines: list[FoundLine] = []
    unsearched: list[Unsearched] = []
    match_count = 0
    truncated = False
    timed_out = False
    with closing(results):
        try:
            for found in results:
                if found.path not in selected:
                    selected[found.path] = (
                        not include or any(match_glob(found.path, glob) for glob in include)
                    ) and not any(match_glob(found.path, glob) for glob in exclude)
                if isinstance(found, Unsearched):
                    if selected[found.path] or (root / found.path).is_dir():
                        unsearched.append(found)
                    continue
                if enough.is_set() or not selected[found.path]:
                    continue
                if found.match_start is not None:
                    if match_count == limit:
                        truncated = True
                        enough.set()
                        continue
                    match_count += 1
                lines.append(found)
        except SearchTimedOutError:
            truncated = timed_out = True
    return _Outcome(lines, match_count, unsearched, truncated=truncated, timed_out=timed_out)


def _render(
    outcome: _Outcome, query: ContentQuery, limit: int, timeout_s: float, *, searched_all: bool
) -> str:
    summary = _summary(outcome, query, limit, timeout_s, searched_all=searched_all)
    output = [summary, *_unsearched_notes(outcome.unsearched)]
    current_path: str | None = None
    for found in outcome.lines:
        if found.path != current_path:
            output.extend(("", found.path))
            current_path = found.path
        separator = "-" if found.match_start is None else ":"
        output.append(f"{found.number}{separator}{_shown_text(found)}")
    return "\n".join(output)


def _summary(
    outcome: _Outcome, query: ContentQuery, limit: int, timeout_s: float, *, searched_all: bool
) -> str:
    if outcome.timed_out:
        return (
            f"TRUNCATED: the search stopped after {timeout_s:g} s with "
            f"{outcome.match_count} matches. {_NARROWING_ADVICE}."
        )
    if outcome.truncated:
        return (
            f"TRUNCATED: only the first {limit} matches are shown. "
            f"{_NARROWING_ADVICE}, or raise limit."
        )
    if not outcome.match_count:
        unsearched = f"binary files and files larger than {query.max_file_bytes} bytes"
        if not query.include_ignored:
            unsearched = f"files excluded by .gitignore (set include_ignored=true), {unsearched}"
        found_nothing = "No matches in the rest" if outcome.unsearched else "No matches"
        if not searched_all:
            found_nothing += (
                " of the paths that exist" if outcome.unsearched else " in the paths that exist"
            )
        return f"{found_nothing}. Not searched: {unsearched}."
    file_count = len({found.path for found in outcome.lines})
    return f"{outcome.match_count} matches in {file_count} files"


def _unsearched_notes(unsearched: list[Unsearched]) -> list[str]:
    paths_by_reason: dict[str, list[str]] = {}
    for path, reason in unsearched:
        paths_by_reason.setdefault(reason, []).append(path)
    notes = []
    for reason, paths in paths_by_reason.items():
        named = ", ".join(paths[:_MAX_NAMED_UNSEARCHED_FILES])
        more = len(paths) - _MAX_NAMED_UNSEARCHED_FILES
        others = f" and {more} more" if more > 0 else ""
        notes.append(f"INCOMPLETE, not fully searched: {named}{others} ({reason})")
    return notes


def _shown_text(found: FoundLine) -> str:
    if found.cut is None and len(found.text) <= _MAX_SHOWN_LINE_CHARS:
        return found.text
    start = max(0, (found.match_start or 0) - _SHOWN_BEFORE_MATCH_CHARS)
    end = start + _MAX_SHOWN_LINE_CHARS
    prefix = "[...]" if start else ""
    suffix = "[...]" if end < len(found.text) else ""
    size = found.cut or f"line has {len(found.text)} characters"
    return f"{prefix}{found.text[start:end]}{suffix} [{size}]"
