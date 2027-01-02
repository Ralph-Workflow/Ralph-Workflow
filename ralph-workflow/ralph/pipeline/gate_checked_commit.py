from __future__ import annotations

from typing import TYPE_CHECKING, Final, NamedTuple

from loguru import logger

from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.subprocess_runner import GitRunOptions, run_git

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "CheckedCommit",
    "checked_state",
    "commit_of_tree",
    "commit_with_subject",
    "in_a_checkout",
]

_MOST_COMMITS_SEARCHED: Final = 1000
_SUBJECT_CHARS: Final = 100
_LOOKUP_TIMEOUT_SECONDS: Final = 30.0
_UNREADABLE: Final[tuple[type[Exception], ...]] = (
    *GIT_FAILURES,
    OSError,
    RuntimeError,
    ValueError,
)


class CheckedCommit(NamedTuple):
    name: str
    commits_ago: int


def in_a_checkout(root: Path) -> bool:
    return any((folder / ".git").exists() for folder in (root, *root.parents))


def checked_state(commit: str, tree_sha: str) -> str:
    return f"commit {commit} (tree {tree_sha[:12]})" if commit else f"tree {tree_sha[:12]}"


def commit_with_subject(root: Path, commit: str) -> str:
    found = _log(root, "--max-count=1", "--format=%h %s", commit, "--")
    return _named(found[0]) if found else ""


def commit_of_tree(root: Path, tree_sha: str) -> CheckedCommit | None:
    searched = f"--max-count={_MOST_COMMITS_SEARCHED}"
    for count, line in enumerate(_log(root, searched, "--format=%T %h %s", "HEAD", "--")):
        tree, _, commit = line.partition(" ")
        if tree == tree_sha:
            return CheckedCommit(_named(commit), count)
    return None


def _named(line: str) -> str:
    short, _, subject = line.partition(" ")
    return f'{short} "{subject[:_SUBJECT_CHARS]}"'


def _log(root: Path, *args: str) -> list[str]:
    try:
        if not in_a_checkout(root):
            return []
        found = run_git(
            ("log", "--no-show-signature", *args),
            cwd=root,
            label="publication-gate-commit",
            options=GitRunOptions(timeout=_LOOKUP_TIMEOUT_SECONDS),
        )
    except _UNREADABLE as exc:
        logger.warning("The commit of a project check could not be read: {}", exc)
        return []
    return found.stdout.splitlines() if found.returncode == 0 else []
