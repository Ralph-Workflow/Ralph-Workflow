from __future__ import annotations

from typing import TYPE_CHECKING

from git import Repo
from loguru import logger

from ralph.display._phase_exit_word import PhaseExitWord
from ralph.display.fault_log import LogDisplayFaults
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.merge import is_ancestor
from ralph.git.operations import get_head_sha
from ralph.pipeline.auto_integrate_remote_sync import remote_sync_enabled, remote_target_name
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.publication_block import PublicationBlock
from ralph.pipeline.publication_gate import red_publication_gate
from ralph.pipeline.rebase_state import RebaseState

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.config.models import UnifiedConfig
    from ralph.display.parallel_display import ParallelDisplay

_WORDS: dict[tuple[bool, PhaseExitWord | None], PhaseExitWord] = {
    (True, None): PhaseExitWord.NOT_PUSHED,
    (True, PhaseExitWord.GATE_RED): PhaseExitWord.NOT_PUSHED_GATE_RED,
    (True, PhaseExitWord.GATE_TIMED_OUT): PhaseExitWord.NOT_PUSHED_GATE_TIMED_OUT,
    (True, PhaseExitWord.GATE_NOT_STARTED): PhaseExitWord.NOT_PUSHED_GATE_NOT_STARTED,
    (False, PhaseExitWord.GATE_RED): PhaseExitWord.GATE_RED,
    (False, PhaseExitWord.GATE_TIMED_OUT): PhaseExitWord.GATE_TIMED_OUT,
    (False, PhaseExitWord.GATE_NOT_STARTED): PhaseExitWord.GATE_NOT_STARTED,
}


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
        word = _WORDS.get((_missing_on_the_remote(root, config, landed, outcome), _gate_word(root)))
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


def _missing_on_the_remote(
    root: Path, config: UnifiedConfig, landed: str, outcome: RebaseState
) -> bool:
    if not remote_sync_enabled(config) or outcome.last_pushed_sha == landed:
        return False
    name = remote_target_name(config)
    with Repo(root) as repo:
        remote = next((remote for remote in repo.remotes if remote.name == name), None)
        if remote is None or outcome.last_target is None:
            return False
        tracked = next(
            (ref.commit.hexsha for ref in remote.refs if ref.remote_head == outcome.last_target),
            None,
        )
    return tracked is None or not is_ancestor(root, landed, tracked)


def _gate_word(root: Path) -> PhaseExitWord | None:
    red = red_publication_gate(root)
    if red is None:
        return None
    if red.invocation_error:
        return PhaseExitWord.GATE_NOT_STARTED
    if red.block is PublicationBlock.GATE_TIMED_OUT:
        return PhaseExitWord.GATE_TIMED_OUT
    return PhaseExitWord.GATE_RED


__all__ = ["integrate_and_name_the_landed_commit"]
