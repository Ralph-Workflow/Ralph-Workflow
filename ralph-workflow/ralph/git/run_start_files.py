from __future__ import annotations

import os
import tempfile
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Final

from git import Repo
from git.exc import GitError, InvalidGitRepositoryError
from loguru import logger

from ralph.git.git_command_queue import route_git_method
from ralph.git.no_longer_ignored import files_to_leave_out
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import (
    atomic_write_bytes_if_changed,
    write_bytes_if_changed,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
    from contextlib import AbstractContextManager

_SETTING: Final = "status.showUntrackedFiles"
_BASELINE_NAME: Final = "ralph-run-start-files"
_COMMAND_BASELINE_ENV: Final = "RALPH_COMMIT_COMMAND_START_FILES"
_NO_LIST: Final = "none"
_NAMED_FILES: Final = 3
_HOW_TO_INCLUDE: Final = "To include one, run `git add <file>`."


def git_hides_new_files(root: Path) -> bool:
    if not root.is_dir():
        return False
    result = run_git(
        ("config", "--default", "normal", "--get", _SETTING), cwd=root, label="git-hides-new-files"
    )
    return result.stdout.strip().lower() in {"no", "false", "off", "0"}


def _untracked_files(repo: Repo) -> tuple[str, ...]:
    raw = route_git_method(
        repo,
        "ls_files",
        ("--others", "--exclude-standard", "-z"),
        {"stdout_as_string": False},
    )
    if not isinstance(raw, bytes):
        raise TypeError("git ls-files did not return bytes")
    names = (os.fsdecode(name) for name in raw.split(b"\0") if name)
    return tuple(
        path for path in names if not path.endswith("/") and not path.startswith(".agent/")
    )


def _fingerprint(root: Path, path: str) -> str:
    try:
        found = (root / path).lstat()
    except OSError:
        return "gone"
    return f"{found.st_ino}:{found.st_size}:{found.st_mtime_ns}"


def _root_of(repo: Repo) -> Path:
    return Path(repo.working_dir)


def _snapshot(repo: Repo) -> dict[str, str]:
    root = _root_of(repo)
    return {path: _fingerprint(root, path) for path in _untracked_files(repo)}


def _write_baseline(target: Path, files: Mapping[str, str]) -> None:
    atomic_write_bytes_if_changed(
        DEFAULT_FILE_BACKEND,
        target,
        b"\0".join(os.fsencode(f"{mark} {path}") for path, mark in files.items()),
        tmp_path=target.with_suffix(".tmp"),
    )


def _run_baseline_path(repo: Repo) -> Path:
    return Path(repo.git_dir) / _BASELINE_NAME


def _read_baseline(path: Path) -> dict[str, str] | None:
    try:
        raw = DEFAULT_FILE_BACKEND.read_bytes(path)
    except FileNotFoundError:
        return None
    records = (os.fsdecode(record).partition(" ") for record in raw.split(b"\0") if record)
    return {name: mark for mark, _, name in records}


def _say_what_stays_out(count: int) -> None:
    if count:
        logger.warning(
            "{} untracked file(s) were already here, and the git setting {}=no hides them, "
            "so Ralph will not commit them. {}",
            count,
            _SETTING,
            _HOW_TO_INCLUDE,
        )


def _some_names(paths: Sequence[str]) -> str:
    more = len(paths) - _NAMED_FILES
    return ", ".join(paths[:_NAMED_FILES]) + (f" and {more} more" if more > 0 else "")


_told_unknown: deque[Path] = deque(maxlen=64)
_told_still_out: deque[Path] = deque(maxlen=64)


def _say_that_the_start_is_unknown(root: Path, count: int) -> None:
    if root in _told_unknown:
        return
    _told_unknown.append(root)
    logger.warning(
        "{} untracked file(s) in {} are hidden by the git setting {}=no. Ralph has no list of "
        "the files that were here when this run started, so it cannot tell which are its own "
        "and commits none of them. {}",
        count,
        root,
        _SETTING,
        _HOW_TO_INCLUDE,
    )


def _say_that_they_still_stay_out(root: Path, paths: Sequence[str]) -> None:
    if root in _told_still_out:
        return
    _told_still_out.append(root)
    logger.warning(
        "{} untracked file(s) in {} were already here, and the git setting {}=no hid them when "
        "this run started. It no longer does, but this run still will not commit them: {}. {}",
        len(paths),
        root,
        _SETTING,
        _some_names(paths),
        _HOW_TO_INCLUDE,
    )


def start_run_baseline(repo_root: Path) -> None:
    if not (repo_root / ".git").exists():
        return
    try:
        with Repo(repo_root) as repo:
            target = _run_baseline_path(repo)
            DEFAULT_FILE_BACKEND.unlink(target, missing_ok=True)
            if git_hides_new_files(repo_root):
                files = _snapshot(repo)
                _write_baseline(target, files)
                _say_what_stays_out(len(files))
    except (GitError, OSError, RuntimeError, ValueError) as exc:
        logger.error("Could not note which untracked files were here at the start: {}", exc)


def finish_run_baseline(repo_root: Path, *, completed: bool) -> None:
    if not (repo_root / ".git").exists():
        return
    try:
        with Repo(repo_root) as repo:
            target = _run_baseline_path(repo)
            before = _read_baseline(target)
            if before is None:
                return
            now = _snapshot(repo)
            _say_what_changed(
                [path for path, mark in now.items() if before.get(path, mark) != mark]
            )
            if completed:
                DEFAULT_FILE_BACKEND.unlink(target, missing_ok=True)
    except (GitError, OSError, RuntimeError, ValueError) as exc:
        logger.error("Could not check the untracked files that were here at the start: {}", exc)


def _say_what_changed(paths: list[str]) -> None:
    if paths:
        logger.warning(
            "{} untracked file(s) that were here before the run changed during the run and were "
            "not committed, because the git setting {}=no hid them when it started: {}. {}",
            len(paths),
            _SETTING,
            _some_names(paths),
            _HOW_TO_INCLUDE,
        )


@contextmanager
def _command_list(named: str) -> Iterator[None]:
    os.environ[_COMMAND_BASELINE_ENV] = named
    try:
        yield
    finally:
        os.environ.pop(_COMMAND_BASELINE_ENV, None)


@contextmanager
def commit_command_baseline(
    repo_root: Path, tmpdir: Callable[[], AbstractContextManager[Path]]
) -> Iterator[None]:
    if not git_hides_new_files(repo_root):
        with _command_list(_NO_LIST):
            yield
        return
    with tmpdir() as directory:
        target = directory / _BASELINE_NAME
        with Repo(repo_root) as repo:
            files = _snapshot(repo)
        _write_baseline(target, files)
        _say_what_stays_out(len(files))
        with _command_list(str(target)):
            yield


def _baseline_in_force(repo: Repo, command_list: str | None) -> dict[str, str] | None:
    if command_list == _NO_LIST:
        return None
    return _read_baseline(Path(command_list) if command_list else _run_baseline_path(repo))


def hidden_new_files(
    repo_root: Path, *, getenv: Callable[[str], str | None] = os.getenv
) -> tuple[str, ...] | None:
    left_out = files_to_leave_out(repo_root)
    if left_out is None:
        return ()
    created = _created_files(repo_root, getenv)
    if not left_out:
        return created
    if created is None:
        with Repo(repo_root, search_parent_directories=True) as repo:
            created = _untracked_files(repo)
    return tuple(path for path in created if path not in left_out)


def _created_files(repo_root: Path, getenv: Callable[[str], str | None]) -> tuple[str, ...] | None:
    if not repo_root.is_dir():
        return None
    hides = git_hides_new_files(repo_root)
    try:
        opened = Repo(repo_root, search_parent_directories=True)
    except InvalidGitRepositoryError:
        if hides:
            raise
        return None
    with opened as repo:
        before = _baseline_in_force(repo, getenv(_COMMAND_BASELINE_ENV))
        if before is None and not hides:
            return None
        untracked = _untracked_files(repo)
        root = _root_of(repo)
        if before is None:
            if untracked:
                _say_that_the_start_is_unknown(root, len(untracked))
            return ()
        marks_before = frozenset(before.values())
        created = tuple(
            path
            for path in untracked
            if path not in before and _fingerprint(root, path) not in marks_before
        )
        if not hides and len(created) < len(untracked):
            still_out = frozenset(untracked).difference(created)
            _say_that_they_still_stay_out(root, sorted(still_out))
        return created


def untracked_status_args(created: tuple[str, ...] | None) -> tuple[str, ...]:
    return () if created is None else ("--untracked-files=no",)


def add_hidden_new_files(repo: Repo, paths: Iterable[str]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        listing = Path(directory) / "paths"
        write_bytes_if_changed(
            DEFAULT_FILE_BACKEND, listing, b"\0".join(os.fsencode(path) for path in paths)
        )
        with repo.git.custom_environment(GIT_LITERAL_PATHSPECS="1"):
            route_git_method(
                repo, "add", (f"--pathspec-from-file={listing}", "--pathspec-file-nul")
            )


__all__ = [
    "add_hidden_new_files",
    "commit_command_baseline",
    "finish_run_baseline",
    "git_hides_new_files",
    "hidden_new_files",
    "start_run_baseline",
    "untracked_status_args",
]
