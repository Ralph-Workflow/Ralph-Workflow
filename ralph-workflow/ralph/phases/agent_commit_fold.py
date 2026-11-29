from __future__ import annotations

from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.subprocess_runner import run_git

if TYPE_CHECKING:
    from pathlib import Path

_MAX_UNPUBLISHED_COMMITS: Final[int] = 50
_REFLOG_DEPTH: Final[int] = 500
_PLAIN_COMMIT_ACTIONS: Final[tuple[str, ...]] = ("commit:", "commit (amend):")
_FIELD: Final[str] = "\x00"


def _lines(repo_root: Path, args: tuple[str, ...], label: str) -> list[str] | None:
    result = run_git(args, cwd=repo_root, label=label)
    return result.stdout.splitlines() if result.returncode == 0 else None


def _plain_commit_shas(repo_root: Path) -> set[str]:
    lines = _lines(
        repo_root,
        ("reflog", "show", f"--max-count={_REFLOG_DEPTH}", "--format=%H%x00%gs", "HEAD"),
        "commit-review:agent-commit-reflog",
    )
    shas: set[str] = set()
    for line in lines or ():
        sha, _sep, action = line.partition(_FIELD)
        if action.startswith(_PLAIN_COMMIT_ACTIONS):
            shas.add(sha)
    return shas


def fold_agent_commits(repo_root: Path) -> int:
    try:
        return _fold(repo_root)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Could not check for commits made outside Ralph Workflow: {}", exc)
        return 0


def _fold(repo_root: Path) -> int:
    remotes = _lines(repo_root, ("remote",), "commit-review:agent-commit-remotes")
    if not remotes:
        return 0
    unpublished = _lines(
        repo_root,
        ("rev-list", "--reverse", "HEAD", "--not", "--remotes"),
        "commit-review:agent-commit-unpublished",
    )
    if not unpublished or len(unpublished) > _MAX_UNPUBLISHED_COMMITS:
        return 0
    plain = _plain_commit_shas(repo_root)
    first = next((index for index, sha in enumerate(unpublished) if sha in plain), None)
    if first is None:
        return 0
    folded = len(unpublished) - first
    result = run_git(
        ("reset", "--soft", f"{unpublished[first]}^"),
        cwd=repo_root,
        label="commit-review:agent-commit-fold",
    )
    if result.returncode != 0:
        logger.warning("Could not fold commits made outside Ralph Workflow: {}", result.stderr)
        return 0
    logger.warning(
        "Folded {} unpublished commit(s) made outside Ralph Workflow's commit path back into "
        "the proposal so commit review sees them (first: {})",
        folded,
        unpublished[first][:9],
    )
    return folded


__all__ = ["fold_agent_commits"]
