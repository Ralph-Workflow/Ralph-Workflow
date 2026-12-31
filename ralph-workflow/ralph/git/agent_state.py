from __future__ import annotations

import os
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Final

from git import Repo
from git.exc import GitCommandError, GitError, InvalidGitRepositoryError
from loguru import logger

from ralph.git.errors import GitOperationError
from ralph.git.git_command_queue import route_git_method
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.phases._agent_internal_paths import (
    is_agent_internal_path,
    is_log_or_checkpoint_of_ralph,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    GitCall = Callable[[str, tuple[str, ...]], object]

AGENT_STATE_DIR: Final[str] = ".agent"
_NAMED_FILES: Final[int] = 5
WITHOUT_AGENT_STATE: Final[tuple[str, ...]] = (
    "--",
    ".",
    f":(exclude){AGENT_STATE_DIR}",
)
_UNFINISHED: Final[tuple[str, ...]] = (
    "rebase-merge",
    "rebase-apply",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
)
_PARENT_REFS: Final[tuple[str, ...]] = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REBASE_HEAD")


def is_agent_state(path: str) -> bool:
    return path == AGENT_STATE_DIR or path.startswith(f"{AGENT_STATE_DIR}/")


def _has_a_commit(call_git: GitCall) -> bool:
    try:
        call_git("rev_parse", ("--verify", "--quiet", "HEAD"))
    except GitCommandError:
        return False
    return True


def is_in_head(call_git: GitCall, path: str) -> bool:
    name = f":(top,literal){Path(path).as_posix()}"
    return _has_a_commit(call_git) and bool(
        call_git("ls_tree", ("-r", "-z", "--name-only", "HEAD", "--", name))
    )


def names_in_head(call_git: GitCall) -> frozenset[str]:
    if not _has_a_commit(call_git):
        return frozenset()
    listing = str(call_git("ls_tree", ("-r", "-z", "--name-only", "HEAD")))
    return frozenset(name for name in listing.split("\0") if name)


def project_tracks(repo_root: Path, path: str) -> bool:
    try:
        repo = Repo(repo_root, search_parent_directories=False)
    except InvalidGitRepositoryError:
        return False
    name = f":(top,literal){Path(path).as_posix()}"
    try:
        if route_git_method(repo, "ls_files", ("-z", "--cached", "--", name)):
            return True
        return is_in_head(partial(route_git_method, repo), path)
    except (GitError, OSError, RuntimeError, ValueError):
        return True
    finally:
        repo.close()


def has_unfinished_operation(git_dir: Path) -> bool:
    return any((git_dir / name).exists() for name in _UNFINISHED)


def _staged_deletions(call_git: GitCall, *where: str) -> list[str]:
    listing = call_git(
        "diff",
        (
            "--cached",
            "--name-only",
            "--no-renames",
            "--diff-filter=D",
            "-z",
            "HEAD",
            "--",
            *where,
        ),
    )
    return [name for name in str(listing).split("\0") if name]


def _top(names: Iterable[str]) -> tuple[str, ...]:
    return tuple(f":(top,literal){name}" for name in names)


def is_there(file: Path) -> bool:
    return file.is_symlink() or DEFAULT_FILE_BACKEND.exists(file)


def _restore_untracked_agent_files(repo: Repo, root: Path) -> None:
    call_git: GitCall = partial(route_git_method, repo)
    if has_unfinished_operation(Path(repo.git_dir)) or not _has_a_commit(call_git):
        return
    names = [
        name
        for name in _staged_deletions(call_git, *_top((AGENT_STATE_DIR, "checkpoint.json")))
        if is_agent_internal_path(name) and is_there(root / name)
    ]
    if names:
        call_git("reset", ("--quiet", "HEAD", "--", *_top(names)))
        logger.warning(
            "Tracking {} agent file(s) again that were removed from the index but not from "
            "the last commit: {}. A stopped commit review can cause this. If you ran "
            "`git rm --cached` yourself, run it again and commit it before you start "
            "Ralph Workflow.",
            len(names),
            ", ".join(names[:_NAMED_FILES]) + (", ..." if len(names) > _NAMED_FILES else ""),
        )


def restore_untracked_agent_files(repo_root: Path) -> None:
    if not (repo_root / ".git").exists():
        return
    try:
        with Repo(repo_root) as repo:
            _restore_untracked_agent_files(repo, repo_root)
    except (GitError, OSError, RuntimeError, ValueError) as exc:
        logger.warning(
            "Could not track the agent files again that an interrupted review untracked: {}", exc
        )


def keep_agent_state_of_head(call_git: GitCall) -> None:
    if not _has_a_commit(call_git):
        call_git(
            "rm", ("-r", "-f", "--cached", "--quiet", "--ignore-unmatch", "--", AGENT_STATE_DIR)
        )
        return
    removed = [
        name
        for name in _staged_deletions(call_git, AGENT_STATE_DIR)
        if is_log_or_checkpoint_of_ralph(name)
    ]
    call_git("reset", ("--quiet", "HEAD", "--", AGENT_STATE_DIR))
    if removed:
        call_git("rm", ("--cached", "-f", "--quiet", "--", *_top(removed)))


def stages_only_project_files(files: Iterable[str]) -> bool:
    return not any(is_agent_state(path) for path in files)


def _names(listing: object) -> frozenset[str]:
    if not isinstance(listing, bytes):
        raise TypeError("git did not list the agent files as bytes")
    return frozenset(os.fsdecode(name) for name in listing.split(b"\0") if name)


def _drop_agent_state_of_neither_side(repo_root: Path | str) -> None:
    with Repo(repo_root) as repo:
        as_bytes = {"stdout_as_string": False}
        staged = _names(
            route_git_method(repo, "ls_files", ("--cached", "-z", "--", AGENT_STATE_DIR), as_bytes)
        )
        others = [ref for ref in _PARENT_REFS if (Path(repo.git_dir) / ref).exists()]
        if not staged or not others:
            return
        known: frozenset[str] = frozenset().union(
            *(
                _names(
                    route_git_method(
                        repo,
                        "ls_tree",
                        ("-r", "--name-only", "-z", ref, "--", AGENT_STATE_DIR),
                        as_bytes,
                    )
                )
                for ref in ("HEAD", *others)
            )
        )
        extra = sorted(staged - known)
        if extra:
            with repo.git.custom_environment(GIT_LITERAL_PATHSPECS="1"):
                route_git_method(repo, "rm", ("--cached", "-f", "--quiet", "--", *extra))


def drop_agent_state_of_neither_side(repo_root: Path | str) -> None:
    try:
        _drop_agent_state_of_neither_side(repo_root)
    except InvalidGitRepositoryError:
        return
    except (GitError, OSError, TypeError) as exc:
        raise GitOperationError("drop_agent_state", str(exc)) from exc


__all__ = [
    "AGENT_STATE_DIR",
    "WITHOUT_AGENT_STATE",
    "drop_agent_state_of_neither_side",
    "has_unfinished_operation",
    "is_agent_state",
    "is_in_head",
    "is_there",
    "keep_agent_state_of_head",
    "names_in_head",
    "project_tracks",
    "restore_untracked_agent_files",
    "stages_only_project_files",
]
