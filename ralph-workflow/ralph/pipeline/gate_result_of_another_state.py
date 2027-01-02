from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.merge import is_ancestor
from ralph.git.operations import has_uncommitted_changes
from ralph.pipeline.gate_checked_commit import commit_of_tree, commit_with_subject
from ralph.pipeline.gate_passes import clean_passes
from ralph.pipeline.gate_planner_text import notice_from_another_state, notice_of_a_pass

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.pipeline.gate_checked_commit import CheckedCommit
    from ralph.pipeline.gate_passes import GatePass
    from ralph.pipeline.publication_gate import PublicationGateResult
    from ralph.project_policy.verify_command import GateNotice

__all__ = ["notice_for_the_current_state", "pass_that_allows_another_round"]

_UNREADABLE: Final[tuple[type[Exception], ...]] = (
    *GIT_FAILURES,
    OSError,
    RuntimeError,
    ValueError,
)
_MINUTE: Final = 60
_HOUR: Final = 60 * _MINUTE
_DAY: Final = 24 * _HOUR


def notice_for_the_current_state(
    root: Path,
    result: PublicationGateResult,
    record: Path,
    tree_of: Callable[[Path, str], str],
) -> GateNotice | None:
    try:
        current = tree_of(root, "HEAD")
    except _UNREADABLE as exc:
        logger.warning("The current state could not be read for planning: {}", exc)
        current = ""
    passes = [passed for passed in clean_passes(root, result.command) if passed.tree == current]
    known, found = result.checked_commit, commit_of_tree(root, result.tree_sha)
    result = replace(result, checked_commit=found.name if found is not None else known)
    untouched = bool(passes) and _is_untouched(root)
    if current == result.tree_sha:
        ended = _ended_at(result, record)
        newer = ended is not None and passes and passes[0].at > ended
        if not newer or not untouched:
            return result.planning_notice()
    age = _age_of(_ended_at(result, record), exact=result.finished_at > 0)
    place = f"{_place_of(result.tree_sha, known, found)}, {age}"
    if untouched:
        return notice_of_a_pass(result, _pass_of(root, passes[0]), place)
    if result.invocation_error:
        return result.planning_notice()
    if result.awaits_repeat and result.route_backs < result.most_rounds:
        return None
    why = (
        "the current state could not be read"
        if not current
        else "the current commit passed, but there are uncommitted changes here"
        if passes
        else ""
    )
    return notice_from_another_state(result, place, why)


def _pass_of(root: Path, passed: GatePass) -> str:
    where = "here" if passed.worktree == str(root) else "in another worktree"
    commit = commit_with_subject(root, passed.commit) or passed.commit
    unchecked = "" if where == "here" else ", not checked here"
    return f"passed {where} on commit {commit}, {_age_of(passed.at, exact=True)}{unchecked}"


def pass_that_allows_another_round(
    root: Path, feature_sha: str, tree_sha: str, previous: PublicationGateResult, record: Path
) -> str:
    ended = _ended_at(previous, record)
    if ended is None or previous.block is None:
        return ""
    passes = clean_passes(root, previous.command)
    if any(passed.tree in {previous.tree_sha, tree_sha} for passed in passes):
        return ""
    try:
        return next(
            (
                commit_with_subject(root, passed.commit) or passed.commit
                for passed in passes
                if passed.at > ended and is_ancestor(root, passed.commit, feature_sha)
            ),
            "",
        )
    except _UNREADABLE as exc:
        logger.warning("Passes since the last red project check could not be compared: {}", exc)
        return ""


def _is_untouched(root: Path) -> bool:
    try:
        return not has_uncommitted_changes(root)
    except _UNREADABLE as exc:
        logger.warning("Uncommitted changes could not be read for planning: {}", exc)
        return False


def _ended_at(result: PublicationGateResult, record: Path) -> float | None:
    if result.finished_at > 0:
        return result.finished_at
    try:
        return record.stat().st_mtime
    except OSError:
        return None


def _age_of(ended: float | None, *, exact: bool) -> str:
    if ended is None:
        return "at an unknown time"
    seconds = max(0.0, time.time() - ended)
    at_least = "" if exact else "at least "
    if seconds < 2 * _HOUR:
        return f"{at_least}{seconds / _MINUTE:.0f} min ago"
    if seconds < 2 * _DAY:
        return f"{at_least}{seconds / _HOUR:.0f} h ago"
    return f"{at_least}{seconds / _DAY:.0f} days ago"


def _place_of(tree_sha: str, known: str, found: CheckedCommit | None) -> str:
    if found is not None and not found.commits_ago:
        return f"on this same state (tree {tree_sha[:12]})"
    if found is not None:
        commits = "1 commit" if found.commits_ago == 1 else f"{found.commits_ago} commits"
        return f"on commit {found.name}, {commits} ago (tree {tree_sha[:12]})"
    if known:
        return f"on commit {known}, which is no longer in the history (tree {tree_sha[:12]})"
    return f"on an earlier state that is no longer in the history (tree {tree_sha[:12]})"
