from __future__ import annotations

from ralph.agents.agent_activity_kind import AgentActivityKind
from ralph.pipeline.attempt_result import AttemptResult
from ralph.pipeline.events import PipelineEvent
from ralph.recovery.attempt_facts import AttemptFacts
from ralph.recovery.attempt_outcome import AttemptOutcome
from ralph.recovery.attempt_outcome_kind import AttemptOutcomeKind


def attempt_result_showing_work(agent_worked: bool) -> AttemptResult | None:
    if not agent_worked:
        return None
    outcome = AttemptOutcome(AttemptOutcomeKind.UNKNOWN, None, None, "agent worked")
    return AttemptResult(
        PipelineEvent.AGENT_FAILURE,
        AttemptFacts(event_kinds=(AgentActivityKind.TOOL_USE.value,)),
        outcome,
        ((1, outcome),),
    )


__all__ = ["attempt_result_showing_work"]
