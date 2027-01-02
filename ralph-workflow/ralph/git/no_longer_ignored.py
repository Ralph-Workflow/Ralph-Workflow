from __future__ import annotations

import json
import shlex
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final, NamedTuple, cast

from ralph.checked_accessors import as_mapping, as_str_list
from ralph.git._held_back_state import worktree_git_dir
from ralph.git._said_once import warn_once
from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.hardening import parse_porcelain_z
from ralph.git.kept_versions import keep_versions
from ralph.git.listing_answers import WITH_A_HEADER, changes_in
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_bytes_if_changed

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

__all__ = [
    "files_to_leave_out",
    "ignored_names",
    "is_inside",
    "leave_out_of_the_index",
    "watching_ignored_files",
]

_RECORD: Final = "ralph-no-longer-ignored.json"
_AGENT_STATE: Final = ".agent"
_LEFT_OUT: Final = "no longer ignored"
_NO_ANSWER: Final = "ignored files unknown"
_NAMED_ONE_BY_ONE: Final = 3
_FAILURES: Final[tuple[type[Exception], ...]] = (*GIT_FAILURES, TypeError)
_watched: ContextVar[frozenset[Path]] = ContextVar("watched_ignored_files", default=frozenset())


class _Record(NamedTuple):
    before: frozenset[str] | None
    held: frozenset[str]


_NOTHING: Final = _Record(None, frozenset())


def is_inside(known: frozenset[str], path: str) -> bool:
    return not known.isdisjoint((path, *map(str, PurePosixPath(path).parents)))


def _changes(root: Path, *options: str) -> list[tuple[str, str]]:
    result = run_git(
        ("status", "--porcelain", *WITH_A_HEADER, "-z", "--no-renames", *options),
        cwd=root,
        label="git-no-longer-ignored",
        options=GitRunOptions(text=False, undecodable="surrogateescape"),
    )
    changes = changes_in(result.stdout) if result.returncode == 0 else None
    if changes is None:
        said = result.stderr.strip().partition("\n")[0]
        raise RuntimeError(said or "`git status` gave no complete answer")
    return [
        (entry.xy, entry.path.rstrip("/"))
        for entry in parse_porcelain_z(changes)
        if PurePosixPath(entry.path).parts[:1] != (_AGENT_STATE,)
    ]


def ignored_names(root: Path) -> frozenset[str]:
    listed = _changes(root, "--ignored=traditional", "--untracked-files=normal")
    return frozenset(path for status, path in listed if status == "!!")


def _record_file(root: Path) -> Path | None:
    git_dir = worktree_git_dir(root)
    return None if git_dir is None else git_dir / _RECORD


def _read(file: Path) -> _Record | None:
    if not DEFAULT_FILE_BACKEND.exists(file):
        return None
    noted = cast("object", json.loads(DEFAULT_FILE_BACKEND.read_bytes(file)))
    fields = as_mapping(noted, field=_RECORD)
    before = fields.get("before")
    return _Record(
        None if before is None else frozenset(as_str_list(before, field="before")),
        frozenset(as_str_list(fields.get("held"), field="held")),
    )


def _write(file: Path, record: _Record) -> None:
    if record == _NOTHING:
        DEFAULT_FILE_BACKEND.unlink(file, missing_ok=True)
        return
    fields = {
        "before": None if record.before is None else sorted(record.before),
        "held": sorted(record.held),
    }
    atomic_write_bytes_if_changed(
        DEFAULT_FILE_BACKEND, file, json.dumps(fields).encode(), tmp_path=file.with_suffix(".tmp")
    )


def _settled(root: Path, file: Path) -> frozenset[str]:
    record = _read(file)
    if record is None:
        return frozenset()
    listed = _changes(root, "--untracked-files=all")
    not_in_head = {path for status, path in listed if status == "??" or "A" in status}
    held = frozenset(
        path
        for path in not_in_head
        if path in record.held or (record.before is not None and is_inside(record.before, path))
    )
    _write(file, _Record(None, held))
    _name(root, held)
    return held


def _name(root: Path, held: frozenset[str]) -> None:
    if not held:
        return
    first = shlex.quote(_printable(min(held)))
    warn_once(
        _LEFT_OUT,
        root,
        f"git ignored these files in {root} until an update changed the ignore rules: "
        f"{_shown(held)}. They stay as they are on disk, and Ralph Workflow leaves them out of "
        "its commits. To keep them private, add them to `.gitignore`. If one belongs in the "
        "repository, add it and commit it yourself, for example with "
        f"`git -C {shlex.quote(str(root))} add -- {first}` and then `git commit`",
    )


def _printable(name: str) -> str:
    return name.encode(errors="backslashreplace").decode()


def _shown(paths: Iterable[str]) -> str:
    sorted_paths = sorted(map(_printable, paths))
    in_folder = Counter(path.partition("/")[0] for path in sorted_paths if "/" in path)
    many = {folder: count for folder, count in in_folder.items() if count > _NAMED_ONE_BY_ONE}
    lines = [path for path in sorted_paths if path.partition("/")[0] not in many]
    lines += [f"{folder}/ ({count} files)" for folder, count in many.items()]
    return ", ".join(sorted(lines))


def _note(root: Path, file: Path) -> None:
    held = _settled(root, file)
    _write(file, _Record(ignored_names(root), held))


def _why_the_update_waits(root: Path, file: Path) -> str:
    try:
        _note(root, file)
    except _FAILURES as exc:
        return (
            f"the update of {root} waits, because git did not say which files it ignores there "
            f"({exc}). Otherwise a private file could get into a commit"
        )
    return ""


@contextmanager
def watching_ignored_files(root: Path) -> Iterator[str]:
    file = _record_file(root)
    watched = _watched.get()
    if file is None or root in watched:
        yield ""
        return
    waits = _why_the_update_waits(root, file)
    token = _watched.set(watched if waits else watched | {root})
    try:
        yield waits
    finally:
        _watched.reset(token)
        if not waits:
            files_to_leave_out(root)


def files_to_leave_out(root: Path) -> frozenset[str] | None:
    file = _record_file(root)
    if file is None:
        return frozenset()
    try:
        record = _read(file)
        held = _settled(root, file)
        if record is not None and record.before is not None and root in _watched.get():
            _write(file, _Record(record.before, held))
    except _FAILURES as exc:
        warn_once(
            _NO_ANSWER,
            root,
            f"Ralph Workflow commits no new file in {root} for now, because it cannot tell which "
            f"files git ignored before the last update: {exc}. Check that `git status` works "
            f"there. If {file} is damaged, look through the new files yourself and then delete it",
        )
        return None
    return held


def leave_out_of_the_index(
    root: Path, unstage: Callable[[str, tuple[str, ...]], object]
) -> frozenset[str]:
    held = files_to_leave_out(root)
    if held is None:
        held = frozenset(path for status, path in _changes(root) if "A" in status)
    if not held:
        return frozenset()
    rows = run_git(
        ("--literal-pathspecs", "ls-files", "-s", "-z", "--", *sorted(held)),
        cwd=root,
        label="git-no-longer-ignored",
        options=GitRunOptions(check=True, text=False, undecodable="surrogateescape"),
    ).stdout
    staged = {
        path: (facts.split(" ")[0], facts.split(" ")[1])
        for facts, _, path in (row.partition("\t") for row in rows.split("\0") if row)
    }
    if staged:
        _keep_staged_versions(root, staged)
        unstage("rm", ("--cached", "-f", "-q", "--ignore-unmatch", "--", *sorted(staged)))
    return held


def _keep_staged_versions(root: Path, staged: dict[str, tuple[str, str]]) -> None:
    on_disk = run_git(
        ("--literal-pathspecs", "diff-files", "--name-only", "-z", "--", *sorted(staged)),
        cwd=root,
        label="git-no-longer-ignored",
        options=GitRunOptions(check=True, text=False, undecodable="surrogateescape"),
    ).stdout
    differ = {path: staged[path] for path in on_disk.split("\0") if path in staged}
    if not differ:
        return
    ref = keep_versions(root, "left-out", {"staged": differ})
    warn_once(
        _LEFT_OUT,
        root,
        f"the staged versions of {_shown(differ)} in {root} differ from the files on disk. They "
        f"are kept in {ref}, only in this repository",
    )
