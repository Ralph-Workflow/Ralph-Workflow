from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import strategy_for_transport
from ralph.agents.idle_watchdog import TimeoutPolicy, WatchdogFireReason
from ralph.agents.invoke import (
    AgentInactivityTimeoutError,
    AgentInvocationError,
    CompletionCheckOptions,
    InactivityTimeoutOpts,
    PiProviderFailureExitError,
    QuotaExhaustedError,
    attempt_facts_for_failure,
    check_process_result,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.recovery.agent_failure_ledger import Cooldown
from ralph.recovery.attempt_facts import AttemptFacts, TerminationIssuer, TerminationRecord
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.unavailability_reason import UnavailabilityReason
from tests.fake_handle import _FakeHandle

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_one_refusal_reported_by_pi_cools_the_agent_for_the_status_the_provider_sent": (
        "a limit on the request frequency is no longer called out_of_credits; the helper now takes the "
        "signal from the raised error instead of a fixed name; a limit on the request rate now has the reason "
        "request_rate_limited of its own instead of provider_unavailable"
    ),
    "test_silence_after_a_refusal_cools_the_agent_for_the_refusal": (
        "a limit on the request frequency is no longer called out_of_credits; the cooldown is still asserted; "
        "its reason is now request_rate_limited instead of provider_unavailable"
    ),
}

if TYPE_CHECKING:
    from pathlib import Path

_PHASE = "development_analysis"
_KIMI = "pi/omnirouter/kmc/kimi-for-coding"
_ROUTER_LOCKED_UNTIL_WEEKLY_RESET = (
    '503: {"message":"[kimi-coding/kimi-for-coding] Unavailable (reset after 83h 18m 19s)",'
    '"retry_after":299899,"reset_at":"2026-12-03T18:47:13.001Z"}'
)
_PROVIDER_WEEKLY_LIMIT = (
    "[429]: You've reached your weekly (7-day) usage limit. Your quota will reset when the "
    "current 7-day window ends."
)
_ROUTED_FAIR_USE_REFUSAL = (
    "[zai/glm-5.3-flash] [429]: Your account's current usage pattern does not comply with the "
    "Fair Usage Policy, and your request frequency has been limited. (reset after 2s)"
)
_SHORT_RETRY_AFTER = '503: {"message":"Unavailable","retry_after":900}'
_NO_STATED_RESET = '503: {"message":"Service Unavailable"}'
_OMNIROUTER_ISO_RETRY_WITH_RESET_SECONDS = (
    '429: {"message":"All credentials for model gpt-5.6-sol-low are cooling down",'
    '"type":"rate_limit_error","code":"model_cooldown","model":"gpt-5.6-sol-low",'
    '"reset_seconds":98,"retry_after":"2026-12-29T01:35:53.438Z","credentials_cooling":3}'
)
_ISO_RETRY_AFTER_ONLY = (
    '429: {"message":"All credentials cooling down","type":"rate_limit_error",'
    '"retry_after":"2026-12-29T01:35:53.438Z"}'
)
_HTTP_DATE_RETRY_AFTER = (
    '429: {"message":"Rate limited","retry_after":"Tue, 29 Dec 2026 01:35:53 GMT"}'
)
_PAST_ISO_RETRY_AFTER = '429: {"message":"Rate limited","retry_after":"2020-01-01T00:00:00Z"}'
_WALL_NOW_2026 = datetime(2026, 12, 29, 1, 34, 16, tzinfo=UTC)


def _pi_frames_for(error: str) -> list[str]:
    return [
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "content": [],
                    "stopReason": "error",
                    "errorMessage": error,
                },
            }
        ),
        json.dumps({"type": "auto_retry_end", "success": False, "attempt": 3, "finalError": error}),
        json.dumps({"type": "agent_settled", "aborted": False}),
    ]


def _refusal_raised_by_pi(tmp_path: Path, error: str) -> PiProviderFailureExitError:
    options = CompletionCheckOptions(
        execution_strategy=strategy_for_transport(AgentTransport.PI),
        workspace_path=tmp_path,
        policy=TimeoutPolicy(idle_timeout_seconds=None, parent_exit_grace_seconds=0.0),
    )
    with pytest.raises(PiProviderFailureExitError) as raised:
        check_process_result(_FakeHandle(returncode=0), "pi", _pi_frames_for(error), options)
    return raised.value


def _failure_raised_by_pi(tmp_path: Path, error: str) -> AgentInvocationError:
    options = CompletionCheckOptions(
        execution_strategy=strategy_for_transport(AgentTransport.PI),
        workspace_path=tmp_path,
        policy=TimeoutPolicy(idle_timeout_seconds=None, parent_exit_grace_seconds=0.0),
    )
    frames = _pi_frames_for(error)
    with pytest.raises((PiProviderFailureExitError, QuotaExhaustedError)) as raised:
        check_process_result(_FakeHandle(returncode=0), "pi", frames, options)
    return raised.value


def _live_quota_kill_facts(refusal: QuotaExhaustedError) -> AttemptFacts:
    return AttemptFacts(
        event_kinds=("output_line", "error_line"),
        artifact_valid=False,
        elapsed_to_terminal_ms=500,
        liveness_observed=True,
        subagent_activity_observed=False,
        termination=TerminationRecord.create(
            TerminationIssuer.QUOTA_DETECTOR,
            observed_returncode=-15,
            reported_returncode=-15,
            liveness_observed=True,
        ),
        typed_signal=refusal.typed_signal,
    )


def _controller_after(
    tmp_path: Path,
    error: str,
    *,
    wall_time: datetime | None = None,
) -> RecoveryController:
    clock = FakeClock(start=0.0, wall_time=wall_time)
    controller = RecoveryController(options=RecoveryControllerOptions(clock=clock))
    controller.register_phase_chain(_PHASE, [_KIMI, "claude"])
    refusal = _failure_raised_by_pi(tmp_path, error)
    facts = (
        _live_quota_kill_facts(refusal)
        if isinstance(refusal, QuotaExhaustedError)
        else attempt_facts_for_failure(refusal)
    )
    controller.finalize_attempt(
        _PHASE,
        _KIMI,
        facts=facts,
        attempt_failed=True,
        typed_signal=facts.typed_signal,
        exc=refusal,
    )
    return controller


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (_ROUTER_LOCKED_UNTIL_WEEKLY_RESET, UnavailabilityReason.PROVIDER_UNAVAILABLE),
        (_NO_STATED_RESET, UnavailabilityReason.PROVIDER_UNAVAILABLE),
        (_PROVIDER_WEEKLY_LIMIT, UnavailabilityReason.OUT_OF_CREDITS),
        (_ROUTED_FAIR_USE_REFUSAL, UnavailabilityReason.REQUEST_RATE_LIMITED),
    ],
)
def test_one_refusal_reported_by_pi_cools_the_agent_for_the_status_the_provider_sent(
    tmp_path: Path, error: str, reason: UnavailabilityReason
) -> None:
    controller = _controller_after(tmp_path, error)

    status = controller.agent_eligibility(_PHASE, _KIMI)
    assert isinstance(status, Cooldown)
    assert status.reason == str(reason)


def test_silence_after_a_refusal_cools_the_agent_for_the_refusal(tmp_path: Path) -> None:
    silence = AgentInactivityTimeoutError(
        _KIMI,
        300.0,
        _pi_frames_for(_ROUTED_FAIR_USE_REFUSAL)[:1],
        InactivityTimeoutOpts(
            reason=WatchdogFireReason.NO_OUTPUT_DEADLINE, session_resume_safe=True
        ),
    )

    controller = RecoveryController(options=RecoveryControllerOptions(clock=FakeClock(start=0.0)))
    controller.register_phase_chain(_PHASE, [_KIMI, "claude"])
    facts = attempt_facts_for_failure(silence)
    controller.finalize_attempt(
        _PHASE,
        _KIMI,
        facts=facts,
        attempt_failed=True,
        typed_signal=facts.typed_signal,
        exc=silence,
    )

    status = controller.agent_eligibility(_PHASE, _KIMI)
    assert isinstance(status, Cooldown)
    assert status.reason == str(UnavailabilityReason.REQUEST_RATE_LIMITED)


def test_a_stated_reset_beyond_the_cooldown_cap_cools_the_agent_for_the_whole_cap(
    tmp_path: Path,
) -> None:
    controller = _controller_after(tmp_path, _ROUTER_LOCKED_UNTIL_WEEKLY_RESET)

    wait_ms = controller.earliest_eligible_wait_ms(_PHASE, [_KIMI])
    assert wait_ms is not None
    assert wait_ms >= 5 * 3_600_000


@pytest.mark.parametrize(
    "refusal", ["5-hour third-party usage limit reached", "Third-party quota reached"]
)
def test_third_party_quota_cools_until_the_reported_reset(tmp_path: Path, refusal: str) -> None:
    agent = "agy/claude-sonnet-5-5-medium"
    message = f"error: {refusal}. Switch to Gemini models or wait. Resets in 3h2m4s."
    options = CompletionCheckOptions(
        execution_strategy=strategy_for_transport(AgentTransport.AGY),
        workspace_path=tmp_path,
        policy=TimeoutPolicy(idle_timeout_seconds=None, parent_exit_grace_seconds=0.0),
    )
    with pytest.raises(QuotaExhaustedError) as raised:
        check_process_result(_FakeHandle(returncode=3), agent, [message], options)
    controller = RecoveryController(options=RecoveryControllerOptions(clock=FakeClock(start=0.0)))
    controller.register_phase_chain(_PHASE, [agent, "claude"])
    facts = attempt_facts_for_failure(raised.value)
    controller.finalize_attempt(
        _PHASE,
        agent,
        facts=facts,
        attempt_failed=True,
        typed_signal=facts.typed_signal,
        exc=raised.value,
    )
    assert controller.earliest_eligible_wait_ms(_PHASE, [agent]) == 10_924_000


def test_a_short_stated_retry_after_is_honoured_exactly(tmp_path: Path) -> None:
    controller = _controller_after(tmp_path, _SHORT_RETRY_AFTER)

    wait_ms = controller.earliest_eligible_wait_ms(_PHASE, [_KIMI])
    assert wait_ms is not None
    assert 900_000 <= wait_ms < 1_000_000


def test_the_refusal_keeps_the_frames_pi_reported_it_in(tmp_path: Path) -> None:
    refusal = _refusal_raised_by_pi(tmp_path, _NO_STATED_RESET)

    assert refusal.parsed_output == _pi_frames_for(_NO_STATED_RESET)


def test_iso_retry_after_with_reset_seconds_never_reads_the_year_as_seconds(
    tmp_path: Path,
) -> None:
    controller = _controller_after(
        tmp_path,
        _OMNIROUTER_ISO_RETRY_WITH_RESET_SECONDS,
        wall_time=_WALL_NOW_2026,
    )

    wait_ms = controller.earliest_eligible_wait_ms(_PHASE, [_KIMI])
    assert wait_ms is not None
    assert 98_000 <= wait_ms < 105_000


def test_iso_retry_after_timestamp_computes_delta_from_clock(tmp_path: Path) -> None:
    controller = _controller_after(
        tmp_path,
        _ISO_RETRY_AFTER_ONLY,
        wall_time=_WALL_NOW_2026,
    )

    wait_ms = controller.earliest_eligible_wait_ms(_PHASE, [_KIMI])
    assert wait_ms is not None
    assert 97_000 <= wait_ms < 98_000


def test_http_date_retry_after_computes_delta_from_clock(tmp_path: Path) -> None:
    controller = _controller_after(
        tmp_path,
        _HTTP_DATE_RETRY_AFTER,
        wall_time=_WALL_NOW_2026,
    )

    wait_ms = controller.earliest_eligible_wait_ms(_PHASE, [_KIMI])
    assert wait_ms is not None
    assert 97_000 <= wait_ms < 98_000


def test_past_iso_retry_after_falls_back_to_default_backoff(tmp_path: Path) -> None:
    controller = _controller_after(
        tmp_path,
        _PAST_ISO_RETRY_AFTER,
        wall_time=_WALL_NOW_2026,
    )

    wait_ms = controller.earliest_eligible_wait_ms(_PHASE, [_KIMI])
    assert wait_ms is not None
    assert 60_000 <= wait_ms < 65_000


def test_plain_text_iso_retry_after_header_computes_delta_from_clock(tmp_path: Path) -> None:
    controller = _controller_after(
        tmp_path,
        "429: Too Many Requests; Retry-After: 2026-12-29T01:35:53.438Z",
        wall_time=_WALL_NOW_2026,
    )

    wait_ms = controller.earliest_eligible_wait_ms(_PHASE, [_KIMI])
    assert wait_ms is not None
    assert 97_000 <= wait_ms < 98_000


def test_reset_at_only_json_computes_delta_from_clock(tmp_path: Path) -> None:
    controller = _controller_after(
        tmp_path,
        '429: {"message":"Model cooling down","reset_at":"2026-12-29T01:35:53.438Z"}',
        wall_time=_WALL_NOW_2026,
    )

    wait_ms = controller.earliest_eligible_wait_ms(_PHASE, [_KIMI])
    assert wait_ms is not None
    assert 97_000 <= wait_ms < 98_000


@pytest.mark.parametrize(
    ("detail", "wait_ms"),
    [
        pytest.param(
            "[1308][Usage limit reached for 5 hour. Your limit will reset at 2026-12-30 18:22:23]"
            "[20261230150705ddfa3c2de4a447e5]",
            11_718_000,
            id="reset and request time from the same provider clock",
        ),
        pytest.param(
            "[1308][Usage limit reached for 5 hour. Your limit will reset at 2026-12-30 18:22:23]",
            60_000,
            id="no request time, so the time zone is unknown",
        ),
        pytest.param(
            "[1308][Usage limit reached for 5 hour. Your limit will reset at 2026-12-30 18:22:23]"
            "[20261399999999ddfa3c2de4a447e5]",
            60_000,
            id="the request id does not start with a time",
        ),
        pytest.param(
            "[1308][Usage limit reached for 5 hour. Your limit will reset at 2026-12-30 14:22:23]"
            "[20261230150705ddfa3c2de4a447e5]",
            60_000,
            id="reset before the request",
        ),
    ],
)
def test_a_reset_without_a_time_zone_is_measured_from_the_providers_own_request_time(
    detail: str, wait_ms: int
) -> None:
    agent = "opencode/cliproxy/zai/glm-5.3"
    refusal = QuotaExhaustedError("opencode", detail)
    controller = RecoveryController(
        options=RecoveryControllerOptions(clock=FakeClock(start=0.0, wall_time=_WALL_NOW_2026))
    )
    controller.register_phase_chain(_PHASE, [agent, "claude"])
    facts = _live_quota_kill_facts(refusal)
    controller.finalize_attempt(
        _PHASE,
        agent,
        facts=facts,
        attempt_failed=True,
        typed_signal=facts.typed_signal,
        exc=refusal,
    )

    assert controller.earliest_eligible_wait_ms(_PHASE, [agent]) == wait_ms
