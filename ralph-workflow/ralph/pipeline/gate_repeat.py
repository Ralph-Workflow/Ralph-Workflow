from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.operations import get_head_sha, has_uncommitted_changes
from ralph.pipeline.advisory_gate import run_advisory_publication_gate
from ralph.pipeline.gate_ending import GateEnding
from ralph.pipeline.publication_gate import (
    commit_tree,
    declared_publication_gate,
    last_publication_gate_result,
)

if TYPE_CHECKING:
    from pathlib import Path


def repeat_the_gate_development_was_told_about(root: Path) -> bool:
    try:
        told = last_publication_gate_result(root)
        if (
            told is None
            or not told.awaits_repeat
            or declared_publication_gate(root) != told.command
            or commit_tree(root, "HEAD") != told.tree_sha
            or has_uncommitted_changes(root)
        ):
            return False
        head = get_head_sha(root)
    except GIT_FAILURES as exc:
        logger.warning("The publication gate could not be repeated: {}", exc)
        return False
    logger.info(
        "Repeating the publication gate `{}` on the unchanged tree {}: development was told of a "
        "result that a repeat can settle",
        told.command,
        told.tree_sha,
    )
    return run_advisory_publication_gate(root, head) not in (None, GateEnding.NOT_RUN)


__all__ = ["repeat_the_gate_development_was_told_about"]
