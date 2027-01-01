from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.pipeline.conflict_resolution.conflict_versions import (
    mainline_commit_lines,
    mainline_tip,
)
from ralph.pipeline.resolved_conflicts import ResolvedConflict, commit_records

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


def describe_conflict(
    root: Path, target: str, paths: Sequence[str], *, replayed_sha: str | None
) -> ResolvedConflict:
    ours, replayed, theirs = replayed_sha or "", "", ""
    target_commits: tuple[str, ...] = ()
    try:
        theirs = mainline_tip(root, target, replayed_sha)
        if theirs or replayed_sha:
            target_commits = mainline_commit_lines(
                root, paths, target=target, replayed_sha=replayed_sha
            )
            [commit] = commit_records(root, "-1", replayed_sha or "HEAD")
            ours = commit.sha
            replayed = commit.identity if replayed_sha else ""
    except GIT_CALL_FAILURES as exc:
        logger.warning("The two sides of the conflict could not be named: {}", exc)
    return ResolvedConflict(
        target=target,
        ours=ours,
        theirs=theirs,
        replayed=replayed,
        paths=tuple(paths),
        target_commits=target_commits,
    )


__all__ = ["describe_conflict"]
