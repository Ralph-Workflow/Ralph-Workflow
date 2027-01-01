from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.display._phase_exit_word import PhaseExitWord
from ralph.phases._commit_review_events import (
    CommitReviewGateFailed,
    CommitReviewLoopback,
    CommitReviewRejected,
)
from ralph.pipeline.events import (
    AgentFailureEvent,
    PhaseFailureEvent,
    PipelineEvent,
    PublicationGateFailed,
)

if TYPE_CHECKING:
    from ralph.phases._commit_review_events import CommitReviewEvent
    from ralph.pipeline.events import Event
    from ralph.pipeline.state import PipelineState
    from ralph.policy.models import PipelinePolicy

NO_ARTIFACT_VERDICT = "FAILED (no artifact)"

_FAILURE_EVENTS = (
    PipelineEvent.AGENT_FAILURE,
    PipelineEvent.FIX_FAILURE,
    PipelineEvent.COMMIT_FAILURE,
    PipelineEvent.FAILED,
)
_SKIP_EVENTS = (PipelineEvent.COMMIT_SKIPPED, PipelineEvent.PHASE_ADVANCE)


def phase_exit_word(
    before: PipelineState,
    after: PipelineState,
    event: Event | CommitReviewEvent | None,
    policy: PipelinePolicy,
) -> PhaseExitWord:
    failed_route = policy.recovery.failed_route
    if before.phase == failed_route:
        return PhaseExitWord.RECOVERING
    if isinstance(event, PublicationGateFailed):
        return PhaseExitWord(f"landed, publication gate {event.ending}")
    failed = _event_failed(event)
    if (failed or event is None) and _time_limit_redirected(before, after):
        return PhaseExitWord.TIME_LIMIT
    if failed or after.phase == failed_route:
        return PhaseExitWord.FAILED
    if event is None:
        return _exit_without_event(before, after, policy)
    return _exit_after_event(event)


def _exit_after_event(event: Event | CommitReviewEvent) -> PhaseExitWord:
    if isinstance(event, CommitReviewRejected):
        return PhaseExitWord.SENT_BACK
    return PhaseExitWord.SKIPPED if event in _SKIP_EVENTS else PhaseExitWord.COMPLETED


def shown_exit_word(word: PhaseExitWord | None, artifact_outcome: str) -> PhaseExitWord:
    if word is not None and word is not PhaseExitWord.COMPLETED:
        return word
    if NO_ARTIFACT_VERDICT in artifact_outcome:
        return PhaseExitWord.NO_ARTIFACT
    return PhaseExitWord.PRODUCED if artifact_outcome else PhaseExitWord.COMPLETED


def _event_failed(event: Event | CommitReviewEvent | None) -> bool:
    return (
        isinstance(
            event,
            (AgentFailureEvent, PhaseFailureEvent, CommitReviewGateFailed, CommitReviewLoopback),
        )
        or event in _FAILURE_EVENTS
    )


def _time_limit_redirected(before: PipelineState, after: PipelineState) -> bool:
    return _cycle_limit_redirected(before, after) or _development_limit_redirected(before, after)


def development_round_was_cut(
    before: PipelineState, after: PipelineState, policy: PipelinePolicy
) -> bool:
    return any(
        timebox is not None
        and redirected
        and before.phase in (timebox.guarded_entry, policy.recovery.failed_route)
        and after.phase == timebox.finalization_target
        for timebox, redirected in (
            (policy.development_timebox, _development_limit_redirected(before, after)),
            (policy.cycle_timebox, _cycle_limit_redirected(before, after)),
        )
    )


def _cycle_limit_redirected(before: PipelineState, after: PipelineState) -> bool:
    return after.cycle_timebox_redirects > before.cycle_timebox_redirects


def _development_limit_redirected(before: PipelineState, after: PipelineState) -> bool:
    return (
        after.dev_timebox_redirect_reason is not None
        and after.dev_timebox_redirect_reason != before.dev_timebox_redirect_reason
    )


def _exit_without_event(
    before: PipelineState, after: PipelineState, policy: PipelinePolicy
) -> PhaseExitWord:
    if after.last_error is not None and after.last_error != before.last_error:
        return PhaseExitWord.FAILED
    phase = policy.phases.get(before.phase)
    if phase is not None and (phase.skip_invocation or phase.role == "analysis"):
        return PhaseExitWord.SKIPPED
    return PhaseExitWord.COMPLETED


__all__ = [
    "NO_ARTIFACT_VERDICT",
    "development_round_was_cut",
    "phase_exit_word",
    "shown_exit_word",
]
