from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.agents.invoke import QuotaExhaustedError
from ralph.agents.timeout_clock import FakeClock
from ralph.recovery.agent_failure_ledger import Cooldown
from ralph.recovery.attempt_facts import AttemptFacts, TerminationIssuer, TerminationRecord
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.dead_agent_verdict import TypedSignal
from ralph.recovery.unavailability_reason import UnavailabilityReason

if TYPE_CHECKING:
    from collections.abc import Iterator

_PHASE = "development_commit_review"
_AGENT = "opencode/minimax"
_HOUR_MS = 60 * 60 * 1000


@pytest.fixture
def logged() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", format="{message}")
    yield lines
    logger.remove(sink)


def _controller(clock: FakeClock) -> RecoveryController:
    return RecoveryController(options=RecoveryControllerOptions(clock=clock))


def _refuse_for(controller: RecoveryController, hours: int) -> None:
    signal = TypedSignal(name="QuotaExhaustedError", provider_originated=True)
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
            typed_signal=signal,
        ),
        attempt_failed=True,
        typed_signal=signal,
        exc=QuotaExhaustedError("opencode", f"Usage limit reached. Resets in {hours}h"),
        attempt_duration_ms=0,
    )


def _cooldown_left_ms(controller: RecoveryController, clock: FakeClock) -> int:
    status = controller.agent_eligibility(_PHASE, _AGENT)
    assert isinstance(status, Cooldown)
    assert status.reason == str(UnavailabilityReason.OUT_OF_CREDITS)
    return status.until_ms - int(clock.monotonic() * 1000)


def _logged_durations_ms(logged: list[str]) -> list[int]:
    return [
        int(found.group(1))
        for line in logged
        if (found := re.search(r"cooldown_decision .*?\bduration_ms=(\d+)", line)) is not None
    ]


def test_a_later_reset_replaces_one_that_ends_sooner(logged: list[str]) -> None:
    clock = FakeClock(start=1_000.0)
    controller = _controller(clock)

    _refuse_for(controller, 4)
    clock.advance(3600)
    _refuse_for(controller, 4)

    assert _cooldown_left_ms(controller, clock) == 4 * _HOUR_MS
    assert _logged_durations_ms(logged) == [4 * _HOUR_MS, 4 * _HOUR_MS]


def test_a_sooner_reset_does_not_shorten_one_that_ends_later(logged: list[str]) -> None:
    clock = FakeClock(start=1_000.0)
    controller = _controller(clock)

    _refuse_for(controller, 4)
    clock.advance(3600)
    _refuse_for(controller, 2)

    assert _cooldown_left_ms(controller, clock) == 3 * _HOUR_MS
    assert _logged_durations_ms(logged) == [4 * _HOUR_MS, 3 * _HOUR_MS]


def test_a_held_back_commit_keeps_the_reset_the_provider_named(logged: list[str]) -> None:
    clock = FakeClock(start=1_000.0)
    controller = _controller(clock)

    _refuse_for(controller, 3)
    clock.advance(3600)
    rest_ms = controller.record_rejected_proposal("development", _AGENT)

    assert rest_ms == _cooldown_left_ms(controller, clock) == 2 * _HOUR_MS
    assert _logged_durations_ms(logged) == [3 * _HOUR_MS, 2 * _HOUR_MS]


def test_an_unproductive_agent_keeps_the_reset_the_provider_named(logged: list[str]) -> None:
    clock = FakeClock(start=1_000.0)
    controller = _controller(clock)

    _refuse_for(controller, 3)
    clock.advance(3600)
    for _ in range(3):
        controller.record_attempt_fact(
            _PHASE, _AGENT, artifact_valid=False, workspace_changed=False
        )

    assert _cooldown_left_ms(controller, clock) == 2 * _HOUR_MS
    assert _logged_durations_ms(logged) == [3 * _HOUR_MS, 2 * _HOUR_MS]
