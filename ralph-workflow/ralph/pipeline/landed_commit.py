from __future__ import annotations

from typing import TYPE_CHECKING

from git import Repo
from loguru import logger

from ralph.display._phase_exit_word import PhaseExitWord
from ralph.display.fault_log import LogDisplayFaults
from ralph.git.git_call_policy import GIT_CALL_FAILURES, GIT_FAILURES
from ralph.git.merge import is_ancestor
from ralph.git.operations import get_head_sha
from ralph.pipeline.auto_integrate_remote_sync import remote_sync_enabled, remote_target_name
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.gate_ending import GateEnding, ending_of
from ralph.pipeline.publication_gate import (
    commit_tree,
    declared_publication_gate,
    last_publication_gate_result,
)
from ralph.pipeline.rebase_state import RebaseState

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.config.models import UnifiedConfig
    from ralph.display.parallel_display import ParallelDisplay


def integrate_and_name_the_landed_commit(
    integrate: Callable[[], RebaseState | None],
    *,
    event: object,
    phase: str,
    root: Path,
    config: UnifiedConfig,
    display: ParallelDisplay,
) -> RebaseState | None:
    committed = _new_commit(event, root)
    outcome = integrate()
    if committed is None or not isinstance(outcome, RebaseState) or not outcome.fast_forwarded:
        return outcome
    with LogDisplayFaults():
        landed = get_head_sha(root)
        summary = _landed_summary(root, committed, landed, outcome.last_target)
        if summary is not None:
            display.record_artifact_outcome(summary)
        word = _exit_word(
            missing_on_the_remote=remote_has_commit(root, config, landed, outcome) is False,
            ending=GateEnding.NOT_RUN if outcome.gate_did_not_run else _gate_ending(root, landed),
        )
        if word is not None:
            display.record_phase_exit_word(phase, word)
    return outcome


def _new_commit(event: object, root: Path) -> str | None:
    if event != PipelineEvent.COMMIT_SUCCESS:
        return None
    try:
        return get_head_sha(root)
    except GIT_CALL_FAILURES as exc:
        logger.debug("The new commit could not be read for the phase close: {}", exc)
        return None


def _landed_summary(root: Path, committed: str, landed: str, target: str | None) -> str | None:
    if is_ancestor(root, committed, landed):
        return None
    if _authorship(root, committed) == _authorship(root, landed):
        return f"sha={landed[:8]} (was {committed[:8]})"
    return f"sha={committed[:8]} already on {target or 'the target branch'} as {landed[:8]}"


def _authorship(root: Path, sha: str) -> tuple[str | None, str | None, int]:
    with Repo(root) as repo:
        commit = repo.commit(sha)
        return commit.author.name, commit.author.email, commit.authored_date


def remote_has_commit(
    root: Path, config: UnifiedConfig, landed: str, outcome: RebaseState
) -> bool | None:
    if not remote_sync_enabled(config):
        return None
    if outcome.last_pushed_sha == landed:
        return True
    name = remote_target_name(config)
    with Repo(root) as repo:
        remote = next((remote for remote in repo.remotes if remote.name == name), None)
        if remote is None or outcome.last_target is None:
            return None
        tracked = next(
            (ref.commit.hexsha for ref in remote.refs if ref.remote_head == outcome.last_target),
            None,
        )
    return tracked is not None and is_ancestor(root, landed, tracked)


def _gate_ending(root: Path, landed: str) -> GateEnding | None:
    result = last_publication_gate_result(root)
    if result is None or declared_publication_gate(root) != result.command:
        return None
    try:
        checked = bool(result.tree_sha) and commit_tree(root, landed) == result.tree_sha
    except GIT_FAILURES as exc:
        logger.debug("The tree of the landed commit could not be read: {}", exc)
        return None
    return ending_of(result) if checked else None


def _exit_word(*, missing_on_the_remote: bool, ending: GateEnding | None) -> PhaseExitWord | None:
    place = PhaseExitWord.NOT_PUSHED if missing_on_the_remote else "landed"
    if ending in (None, GateEnding.PASSED):
        return PhaseExitWord.NOT_PUSHED if missing_on_the_remote else None
    return PhaseExitWord(f"{place}, publication gate {ending}")


__all__ = ["integrate_and_name_the_landed_commit", "remote_has_commit"]
