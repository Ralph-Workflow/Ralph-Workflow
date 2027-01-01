from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.git_operation_error import GitOperationError
from ralph.git.subprocess_runner import GitRunOptions, run_git

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from ralph.git.git_run_result import GitRunResult

_UNREADABLE_FOLDER: Final = re.compile(
    r"warning: could not open directory '(?P<path>.*)': (?P<reason>.+)"
)


class GitFileList(NamedTuple):
    entries: frozenset[str]
    unreadable: tuple[tuple[str, str], ...]


def _options(timeout_s: float | None) -> GitRunOptions:
    return GitRunOptions(text=False, undecodable="surrogateescape", timeout=timeout_s)


def _answer(question: str, result: GitRunResult, *, answers: frozenset[int]) -> GitRunResult:
    if result.returncode in answers:
        return result
    reason = result.stderr.strip().partition("\n")[0]
    raise GitOperationError(question, reason or f"git exited {result.returncode}")


def without_entries_behind_links(folder: Path, entries: Iterable[str]) -> Iterator[str]:
    behind_a_link = {"": False}

    def is_behind_a_link(path: str) -> bool:
        if path not in behind_a_link:
            behind_a_link[path] = (
                is_behind_a_link(path.rpartition("/")[0]) or (folder / path).is_symlink()
            )
        return behind_a_link[path]

    return (entry for entry in entries if not is_behind_a_link(entry.rpartition("/")[0]))


def _ls_files(folder: Path, *options: str, timeout_s: float | None) -> GitRunResult:
    try:
        result = run_git(
            ("ls-files", "-z", "--others", "--exclude-standard", *options),
            cwd=folder,
            label="git-file-list",
            options=_options(timeout_s),
        )
    except GIT_CALL_FAILURES as exc:
        raise GitOperationError("ls-files", str(exc)) from exc
    return _answer("ls-files", result, answers=frozenset({0}))


def files_git_does_not_ignore(folder: Path, *, timeout_s: float | None = None) -> GitFileList:
    listed = _ls_files(folder, "--cached", timeout_s=timeout_s)
    warnings = map(_UNREADABLE_FOLDER.fullmatch, listed.stderr.splitlines())
    entries = (entry.rstrip("/") for entry in listed.stdout.split("\0") if entry)
    return GitFileList(
        frozenset(without_entries_behind_links(folder, entries)),
        tuple((found["path"], found["reason"]) for found in warnings if found is not None),
    )


def paths_git_ignores(folder: Path, *, timeout_s: float | None = None) -> frozenset[str]:
    listed = _ls_files(folder, "--ignored", "--directory", timeout_s=timeout_s)
    entries = {entry.rstrip("/") for entry in listed.stdout.split("\0") if entry}
    only_hold_ignored_paths = {
        str(parent) for entry in entries for parent in PurePosixPath(entry).parents
    }
    return frozenset(entries - only_hold_ignored_paths)


def git_ignores_folder(folder: Path, *, timeout_s: float | None = None) -> bool:
    try:
        result = run_git(
            ("check-ignore", "--quiet", "--no-index", "--", "."),
            cwd=folder,
            label="git-ignored-folder",
            options=_options(timeout_s),
        )
    except GIT_CALL_FAILURES as exc:
        raise GitOperationError("check-ignore", str(exc)) from exc
    return _answer("check-ignore", result, answers=frozenset({0, 1})).returncode == 0


__all__ = [
    "GitFileList",
    "files_git_does_not_ignore",
    "git_ignores_folder",
    "paths_git_ignores",
    "without_entries_behind_links",
]
