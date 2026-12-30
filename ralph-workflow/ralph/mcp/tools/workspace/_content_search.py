from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable, Generator, Iterator
from pathlib import Path
from typing import IO, TYPE_CHECKING

from ralph.mcp.tools._git_execution_error import ExecutionError
from ralph.mcp.tools.coordination import InvalidParamsError, ToolError
from ralph.mcp.tools.git_read import run_git_command_lenient
from ralph.mcp.tools.workspace._found_line import FoundLine
from ralph.mcp.tools.workspace._line_search_worker import SearchRequest
from ralph.mcp.tools.workspace._search_timed_out_error import SearchTimedOutError
from ralph.mcp.tools.workspace._unsearched import Unsearched
from ralph.process.manager import (
    DEVNULL,
    PIPE,
    ProcessTerminationIssuer,
    SpawnOptions,
    get_process_manager,
)
from ralph.timeout_defaults import PROCESS_EXIT_WAIT_SECONDS

if TYPE_CHECKING:
    from ralph.mcp.tools.workspace._content_query import ContentQuery

type FindRg = Callable[[], str | None]

SEARCH_TIMEOUT_SECONDS = 30.0
VCS_METADATA_NAMES: frozenset[str] = frozenset({".git", ".hg", ".svn"})
_WORKER_SCRIPT = Path(__file__).with_name("_line_search_worker.py")
_COMPLETED_EXITS = frozenset({0, 1})
_MAX_ERROR_BYTES = 262_144
_RG_LINE = re.compile(
    rb"(?P<path>[^\0]+)\0(?P<number>\d+)(?::(?P<column>\d+):|-)(?P<text>.*)", re.DOTALL
)
_BINARY_NOTICE = re.compile(
    rb"(?P<path>.+): (?:WARNING: stopped searching binary file after match|binary file matches)"
    rb"(?: \(found .*)?"
)
_FILE_ERROR = re.compile(
    r"\w+: (?P<path>[./].*?): (?:IO error for operation on .*?: )?(?P<reason>.+)"
)
_GIT_DIRECTORY_ERROR = re.compile(
    r"warning: could not open directory '(?P<path>.*)': (?P<reason>.+)"
)
_BINARY_REASON = "it has a NUL byte, so matches near or after that byte are not shown"
_REGEX_TOKEN = re.compile(r"\[(?:\\.|[^\]\\])+\]|\\.|[^\\]", re.DOTALL)


type SearchResult = FoundLine | Unsearched


class _SearchFailedError(Exception):
    pass


def find_rg() -> str | None:
    return shutil.which("rg")


def search_content(
    query: ContentQuery,
    root: Path,
    target: Path,
    *,
    find_rg: FindRg,
    timeout_s: float,
    enough: threading.Event,
) -> Generator[SearchResult]:
    _reject_multiline_pattern(query)
    rg = find_rg()
    if rg is not None:
        try:
            yield from _run_search(
                rg_command(rg, query, root, target),
                root,
                timeout_s,
                label="rg-mcp-search",
                enough=enough,
                ends_without_supervisor=True,
            )
        except _SearchFailedError:
            pass
        else:
            return
    yield from _search_with_worker(query, root, target, timeout_s, enough)


def _reject_multiline_pattern(query: ContentQuery) -> None:
    tokens = (token.group() for token in _REGEX_TOKEN.finditer(query.pattern))
    if (query.is_regex and r"\n" in tokens) or "\n" in query.pattern:
        raise InvalidParamsError(
            "The pattern contains a newline, but each line is searched on its own. "
            "Search for one of the lines and use context_before/context_after."
        )


def display_path(root: Path, target: Path) -> str:
    return str(target.relative_to(root)) if target.is_relative_to(root) else str(target)


def _location(root: Path, target: Path) -> str:
    if target == root:
        return "."
    return f"./{target.relative_to(root)}" if target.is_relative_to(root) else str(target)


def rg_command(rg: str, query: ContentQuery, root: Path, target: Path) -> list[str]:
    command = [
        rg,
        "--no-config",
        "--no-heading",
        "--with-filename",
        "--line-number",
        "--column",
        "--null",
        "--color=never",
        "--sort=path",
        "--crlf",
        "--hidden",
        "--no-ignore-dot",
        "--one-file-system",
        "--engine=auto",
        f"--max-filesize={query.max_file_bytes}",
        f"--before-context={query.context_before}",
        f"--after-context={query.context_after}",
        "--case-sensitive" if query.case_sensitive else "--ignore-case",
        *(f"--glob=!{name}" for name in sorted(VCS_METADATA_NAMES)),
    ]
    if query.include_ignored:
        command.append("--no-ignore")
    if not query.is_regex:
        command.append("--fixed-strings")
    if query.whole_word:
        command.append("--word-regexp")
    return [*command, f"--regexp={query.pattern}", "--", _location(root, target)]


def _run_search(
    command: list[str],
    root: Path,
    timeout_s: float,
    *,
    label: str,
    enough: threading.Event,
    ends_without_supervisor: bool = False,
    request: bytes | None = None,
) -> Generator[SearchResult]:
    process = get_process_manager().spawn(
        command,
        SpawnOptions(
            cwd=str(root),
            stdin=DEVNULL if request is None else PIPE,
            stdout=PIPE,
            stderr=PIPE,
            label=label,
            require_direct_parent=ends_without_supervisor,
        ),
    )
    timed_out = threading.Event()
    errors = bytearray()

    def _expire() -> None:
        timed_out.set()
        process.kill(issuer=ProcessTerminationIssuer.CALL_TIMEOUT)

    timer = threading.Timer(timeout_s, _expire)
    timer.daemon = True
    error_reader = threading.Thread(target=_drain, args=(process.stderr, errors), daemon=True)
    returncode: int | None = None
    answered = False
    with process:
        timer.start()
        error_reader.start()
        try:
            _send(process.stdin, request)
            for raw_line in process.stdout or ():
                result = parse_output_line(raw_line)
                if result is not None:
                    answered = True
                    yield result
                    if enough.is_set():
                        break
            else:
                error_reader.join(PROCESS_EXIT_WAIT_SECONDS)
                returncode = process.wait(timeout=PROCESS_EXIT_WAIT_SECONDS)
        finally:
            timer.cancel()
            if returncode is None:
                process.kill(issuer=ProcessTerminationIssuer.OUTPUT_LIMIT)
                error_reader.join(PROCESS_EXIT_WAIT_SECONDS)
    messages = _decode(bytes(errors)).splitlines()
    failed_files = [found for line in messages if (found := parse_file_error(line)) is not None]
    if timed_out.is_set() or enough.is_set():
        yield from failed_files
        if timed_out.is_set():
            raise SearchTimedOutError
        return
    if returncode not in _COMPLETED_EXITS and not failed_files:
        if not answered:
            raise _SearchFailedError(messages[0] if messages else f"exit status {returncode}")
        failed_files.append(Unsearched(".", f"the search stopped early, exit status {returncode}"))
    yield from failed_files


def _drain(pipe: IO[bytes] | None, collected: bytearray) -> None:
    with contextlib.suppress(OSError, ValueError):
        for line in pipe or ():
            if len(collected) < _MAX_ERROR_BYTES:
                collected.extend(line)


def _send(pipe: IO[bytes] | None, request: bytes | None) -> None:
    if pipe is None or request is None:
        return
    with contextlib.suppress(OSError):
        pipe.write(request)
    with contextlib.suppress(OSError):
        pipe.close()


def parse_output_line(raw_line: bytes) -> SearchResult | None:
    line = raw_line.rstrip(b"\r\n")
    parsed = _RG_LINE.fullmatch(line)
    if parsed is None:
        notice = _BINARY_NOTICE.fullmatch(line)
        if notice is None:
            return None
        return Unsearched(_shown_path(os.fsdecode(notice["path"])), _BINARY_REASON)
    column: bytes | None = parsed["column"]
    text: bytes = parsed["text"]
    return FoundLine(
        path=_shown_path(os.fsdecode(parsed["path"])),
        number=int(parsed["number"]),
        text=_decode(text),
        match_start=len(_decode(text[: int(column) - 1])) if column is not None else None,
    )


def parse_file_error(line: str) -> Unsearched | None:
    parsed = _FILE_ERROR.fullmatch(line)
    if parsed is None:
        return None
    return Unsearched(_shown_path(parsed["path"]), parsed["reason"])


def _shown_path(location: str) -> str:
    return location.removeprefix("./")


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _python_pattern(query: ContentQuery) -> str:
    source = query.pattern if query.is_regex else re.escape(query.pattern)
    if query.whole_word:
        source = rf"(?<!\w)(?:{source})(?!\w)"
    try:
        re.compile(source)
    except re.error as exc:
        raise InvalidParamsError(
            f"Invalid regex pattern: {exc}. Set regex=false to search for literal text."
        ) from exc
    return source


def _search_with_worker(
    query: ContentQuery, root: Path, target: Path, timeout_s: float, enough: threading.Event
) -> Generator[SearchResult]:
    pattern = _python_pattern(query)
    deadline = time.monotonic() + timeout_s
    named_file = not target.is_dir()
    unsearched: list[Unsearched] = []
    files = [target]
    if not named_file:
        files = []
        for path in _candidate_files(target, root, query.include_ignored, unsearched):
            if time.monotonic() > deadline:
                raise SearchTimedOutError
            files.append(path)
    request = SearchRequest(
        pattern=pattern,
        case_sensitive=query.case_sensitive,
        context_before=query.context_before,
        context_after=query.context_after,
        max_file_bytes=query.max_file_bytes,
        named_file=named_file,
    )
    listing = "\0".join(_location(root, path) for path in sorted(files))
    try:
        yield from _run_search(
            [sys.executable, "-I", str(_WORKER_SCRIPT)],
            root,
            max(0.0, deadline - time.monotonic()),
            label="python-mcp-search",
            enough=enough,
            request=f"{json.dumps(request)}\n".encode() + os.fsencode(listing),
        )
    except _SearchFailedError as exc:
        raise ToolError(f"The search failed: {exc}") from exc
    yield from unsearched


def _candidate_files(
    directory: Path, root: Path, include_ignored: bool, unsearched: list[Unsearched]
) -> Iterator[Path]:
    listed = None if include_ignored else _unignored_entries(directory, root, unsearched)
    if listed is None:
        yield from _walk_files(directory, root, unsearched)
        return
    for entry in listed:
        path = directory / entry
        if VCS_METADATA_NAMES.isdisjoint(entry.split("/")) and not path.is_symlink():
            if path == directory:
                yield from _walk_files(directory, root, unsearched)
            elif path.is_dir():
                yield from _candidate_files(path, root, include_ignored, unsearched)
            else:
                yield path


def _unignored_entries(
    directory: Path, root: Path, unsearched: list[Unsearched]
) -> set[str] | None:
    try:
        listed = run_git_command_lenient(
            None,
            ["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=directory,
        )
    except ExecutionError:
        return None
    if listed.returncode != 0:
        return None
    for line in os.fsdecode(listed.stderr).splitlines():
        parsed = _GIT_DIRECTORY_ERROR.fullmatch(line)
        if parsed is not None:
            unsearched.append(
                Unsearched(display_path(root, directory / parsed["path"]), parsed["reason"])
            )
    return {os.fsdecode(entry).rstrip("/") for entry in listed.stdout.split(b"\0") if entry}


def _walk_files(directory: Path, root: Path, unsearched: list[Unsearched]) -> Iterator[Path]:
    def _note(error: OSError) -> None:
        failed: str = error.filename
        location = display_path(root, Path(failed))
        unsearched.append(Unsearched(location, error.strerror or str(error)))

    device = directory.stat().st_dev
    for parent, directories, names in os.walk(directory, onerror=_note):
        directories[:] = [
            name
            for name in directories
            if name not in VCS_METADATA_NAMES and (Path(parent) / name).lstat().st_dev == device
        ]
        yield from (Path(parent) / name for name in names if name not in VCS_METADATA_NAMES)
