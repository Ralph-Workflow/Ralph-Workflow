from __future__ import annotations

import json

import pytest

from ralph.agents.invoke import (
    AgentInvocationError,
    QuotaExhaustedError,
    raise_if_quota_exhausted,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.pipeline.retryable_failure import retryable_agent_failure_reason
from ralph.recovery.agent_failure_ledger import Cooldown
from ralph.recovery.attempt_facts import AttemptFacts, TerminationIssuer, TerminationRecord
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.failure_classifier import (
    FailureClassifier,
    provider_text_unavailability_reason,
)
from ralph.recovery.unavailability_reason import UnavailabilityReason

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_cooldown_lasts_as_long_as_before_and_expires": (
        "a limit on the request rate now has the reason request_rate_limited of its own instead of "
        "provider_unavailable; the durations are unchanged and still asserted"
    ),
    "test_a_typed_refusal_gets_the_matching_reason": (
        "a limit on the request rate now has the reason request_rate_limited of its own instead of "
        "provider_unavailable"
    ),
    "test_a_refusal_in_the_output_gets_the_matching_reason": (
        "a limit on the request rate now has the reason request_rate_limited of its own instead of "
        "provider_unavailable"
    ),
    "_USED_UP": (
        "MiniMax documents 2062 as a limit on the request rate; 2056 and 2067 are the used-up plan"
    ),
}

_PHASE = "planning"
_AGENT = "opencode/cliproxy/zai/glm-5.3"

_COOLING = "AI_APICallError: All credentials for model zai/glm-5.3 are cooling down (last error: "
_SHORT = "[1302][Rate limit reached for requests][202612310141592a5c44d160264b24]"
_FIVE_HOURS = "[1308][Usage limit reached for 5 hour. Your limit will reset at 2026-12-30 18:22:23]"
_MONTH = "[1310][Weekly/Monthly Limit Exhausted. Your limit will reset at 2026-11-20 02:24:59]"

_MONTH_WITHOUT_NUMBER = (
    "[zai/glm-5.3] [429]: Weekly/Monthly Limit Exhausted. Your limit will reset at "
    "2026-10-22 02:24:59"
)

_REQUEST_RATE = [
    f"AI_APICallError: {_SHORT}",
    f"{_COOLING}{_SHORT})",
    f"{_COOLING}[1313][Your request frequency has been limited.][2026123101...)",
    "AI_APICallError: rate limit exceeded(TPM) (1039)",
    "AI_APICallError: Token Plan rate limit reached: Upgrade your Token Plan. (2062)",
]
_USED_UP = [
    f"AI_APICallError: {_FIVE_HOURS}",
    f"{_COOLING}{_FIVE_HOURS})",
    f"AI_APICallError: {_MONTH}",
    f"{_COOLING}{_MONTH})",
    f"AI_APICallError: {_MONTH_WITHOUT_NUMBER}",
    "HTTP 429 Too Many Requests",
    "API Error: Request rejected (429)",
    "You have reached your specified workspace API usage limits.",
    "ActionRequiredError: You've hit your usage limit",
    "You have hit your usage limit.",
]
_ONLY_ANNOUNCED = [
    "You have used 80% of your weekly/monthly limit",
    "Your weekly/monthly limit will reset at 2026-11-20 02:24:59",
    "[1310][Weekly/Monthly Limit: 80% used]",
    "You have used 80% of your Token Plan usage limit",
    "Your Token Plan rate limit is 500 requests per minute",
    "You are about to hit your usage limit",
    "Your usage limits will reset on 10/30/2026",
    "You have used 80% of your workspace API usage limits",
    "indexed files (2067)",
    "indexed files (2062)",
    "indexed files (429)",
]
_CASES = [
    *((text, UnavailabilityReason.REQUEST_RATE_LIMITED) for text in _REQUEST_RATE),
    *((text, UnavailabilityReason.OUT_OF_CREDITS) for text in _USED_UP),
]


@pytest.mark.parametrize("text", _ONLY_ANNOUNCED)
def test_a_text_that_only_announces_or_counts_is_no_refusal(text: str) -> None:
    raise_if_quota_exhausted("opencode", text, [text], include_output=True)

    assert provider_text_unavailability_reason([text]) is None


@pytest.mark.parametrize("text", _USED_UP)
def test_a_real_refusal_on_stderr_is_recognised(text: str) -> None:
    with pytest.raises(QuotaExhaustedError):
        raise_if_quota_exhausted("opencode", text, None, include_output=False)


def _refuse(controller: RecoveryController, text: str) -> None:
    refusal = QuotaExhaustedError("opencode", text, returncode=-15)
    controller.finalize_attempt(
        _PHASE,
        _AGENT,
        facts=AttemptFacts(
            event_kinds=("output_line",),
            liveness_observed=True,
            termination=TerminationRecord.create(
                TerminationIssuer.QUOTA_DETECTOR,
                observed_returncode=-15,
                reported_returncode=-15,
                liveness_observed=True,
            ),
            typed_signal=refusal.typed_signal,
        ),
        attempt_failed=True,
        typed_signal=refusal.typed_signal,
        exc=refusal,
        attempt_duration_ms=0,
    )


@pytest.mark.parametrize("text", _REQUEST_RATE)
def test_the_message_names_the_request_rate(text: str) -> None:
    message = str(QuotaExhaustedError("opencode", text))

    assert "the provider limits the request rate for now" in message
    assert "exhausted" not in message


@pytest.mark.parametrize("text", _REQUEST_RATE)
def test_the_cooldown_lasts_as_long_as_before_and_expires(text: str) -> None:
    clock = FakeClock(start=1_000.0)
    controller = RecoveryController(options=RecoveryControllerOptions(clock=clock))

    for seconds in (60, 120, 240):
        _refuse(controller, text)
        status = controller.agent_eligibility(_PHASE, _AGENT)
        assert isinstance(status, Cooldown)
        assert status.reason == str(UnavailabilityReason.REQUEST_RATE_LIMITED)
        assert status.until_ms - int(clock.monotonic() * 1000) == seconds * 1000
        clock.advance(seconds)
        assert controller.agent_eligibility(_PHASE, _AGENT).is_eligible


@pytest.mark.parametrize(("text", "reason"), _CASES)
def test_a_typed_refusal_gets_the_matching_reason(text: str, reason: UnavailabilityReason) -> None:
    refusal = QuotaExhaustedError("opencode", text)

    failure = FailureClassifier().classify(refusal, phase=_PHASE, agent=_AGENT)

    assert failure.is_unavailable
    assert not failure.counts_against_budget
    assert failure.unavailability_reason == reason
    assert ("limit is exhausted" in failure.reason) == (
        reason is UnavailabilityReason.OUT_OF_CREDITS
    )
    assert retryable_agent_failure_reason(refusal, TimeoutError) is None


@pytest.mark.parametrize(("text", "reason"), _CASES)
def test_a_refusal_in_the_output_gets_the_matching_reason(
    text: str, reason: UnavailabilityReason
) -> None:
    clock = FakeClock(start=1_000.0)
    controller = RecoveryController(options=RecoveryControllerOptions(clock=clock))
    failure = AgentInvocationError(
        "codex", 1, "exit", parsed_output=[json.dumps({"type": "error", "message": text})]
    )

    controller.finalize_attempt(
        _PHASE, _AGENT, facts=AttemptFacts(), attempt_failed=True, exc=failure
    )

    status = controller.agent_eligibility(_PHASE, _AGENT)
    assert isinstance(status, Cooldown)
    assert status.reason == str(reason)
