from __future__ import annotations

from ralph.agents.invoke import AgentInactivityTimeoutError, PiProviderFailureExitError
from ralph.pipeline.agent_retry_decision import resolve_retry_intent
from ralph.recovery.failure_classifier import FailureClassifier
from ralph.recovery.unavailability_reason import UnavailabilityReason

_KIMI_UNAVAILABLE = (
    '503: {"message":"[kimi-coding/kimi-for-coding] Unavailable (reset after 87h 12m 58s)",'
    '"retry_after":313978,"reset_at":"2026-12-03T18:23:24.001Z"}'
)


def test_the_retry_intent_carries_the_provider_failure_itself_not_only_its_name() -> None:
    outage = PiProviderFailureExitError("pi", _KIMI_UNAVAILABLE)

    intent = resolve_retry_intent(
        outage,
        phase="rebase_conflict_resolution",
        agent="pi/omnirouter/kmc/kimi-for-coding",
        session_id=None,
        inactivity_error_type=AgentInactivityTimeoutError,
    )

    assert intent is not None
    assert intent.failure is outage
    classified = FailureClassifier().classify(
        intent.failure,
        phase="rebase_conflict_resolution",
        agent="pi/omnirouter/kmc/kimi-for-coding",
    )
    assert classified.unavailability_reason is UnavailabilityReason.PROVIDER_UNAVAILABLE
