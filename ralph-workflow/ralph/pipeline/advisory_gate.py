from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.pipeline import publication_gate
from ralph.pipeline.gate_ending import GateEnding, ending_of
from ralph.pipeline.own_skill_commit import (
    forget_unchecked_skill_commit,
    note_unchecked_skill_commit,
    tree_before_own_skill_commit,
)
from ralph.pipeline.publication_gate import (
    commit_tree,
    declared_publication_gate,
    last_publication_gate_result,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_WORK_SET_ASIDE: Final[ContextVar[bool]] = ContextVar("work_set_aside", default=False)


@contextmanager
def project_check_waits_for_work(*, set_aside: bool) -> Iterator[None]:
    token = _WORK_SET_ASIDE.set(set_aside)
    try:
        yield
    finally:
        _WORK_SET_ASIDE.reset(token)


def _passed_before_ralphs_skill_update(root: Path, feature_sha: str, published_tree: str) -> bool:
    last = last_publication_gate_result(root)
    return (
        last is not None
        and last.passed
        and last.checked_exact_tree
        and bool(last.tree_sha)
        and last.tree_sha == published_tree
        and last.command == declared_publication_gate(root)
        and tree_before_own_skill_commit(root, feature_sha) == published_tree
    )


def _left_to_the_next_landing(root: Path, feature_sha: str) -> GateEnding | None:
    command = declared_publication_gate(root)
    if command is None:
        return None
    logger.warning(
        "{} has landed, but the project check has not run on it yet, because there is uncommitted "
        "work in {}. It will run with the next integrated commit: {}",
        feature_sha,
        root,
        command,
    )
    return GateEnding.NOT_RUN


def run_advisory_publication_gate(
    root: Path, feature_sha: str, *, published_tree: str = "", uncommitted_work: bool = False
) -> GateEnding | None:
    try:
        if published_tree and commit_tree(root, feature_sha) == published_tree:
            logger.info(
                "Publication gate skipped: {} adds nothing to the tree its target already published",
                feature_sha,
            )
            return None
        if uncommitted_work or _WORK_SET_ASIDE.get():
            return _left_to_the_next_landing(root, feature_sha)
        if _passed_before_ralphs_skill_update(root, feature_sha, published_tree):
            note_unchecked_skill_commit(root, feature_sha)
            logger.info(
                "Project check `{}` left out for now: this landing contains only Ralph Workflow's "
                "own skill update, and the check passed on exactly the files before it. It runs "
                "after the next landing and then covers the update too.",
                declared_publication_gate(root),
            )
            return None
        result = publication_gate.check_publication_gate(root, feature_sha)
        if result is not None and result.passed:
            forget_unchecked_skill_commit(root)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Publication gate could not run on {}: {}", feature_sha, exc)
        return GateEnding.NOT_RUN
    return ending_of(result) if result is not None else None


__all__ = ["project_check_waits_for_work", "run_advisory_publication_gate"]
