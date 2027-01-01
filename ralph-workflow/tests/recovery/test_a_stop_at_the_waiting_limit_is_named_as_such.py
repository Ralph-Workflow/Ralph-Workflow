from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.agents.idle_watchdog import WatchdogFireReason
from ralph.agents.invoke import AgentInactivityTimeoutError, InactivityTimeoutOpts
from ralph.agents.timeout_clock import FakeClock
from ralph.pipeline.previous_agents import how_the_attempt_ended
from ralph.recovery.agent_failure_ledger import Cooldown
from ralph.recovery.attempt_facts import AttemptFacts
from ralph.recovery.classifier import FailureClassifier
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions

if TYPE_CHECKING:
    from collections.abc import Iterator

_PHASE = "planning"
_AGENT = "opencode/zai/glm"


@pytest.fixture
def logged() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", format="{message}")
    yield lines
    logger.remove(sink)


def _stop(rule: WatchdogFireReason) -> AgentInactivityTimeoutError:
    return AgentInactivityTimeoutError(_AGENT, 370.0, opts=InactivityTimeoutOpts(reason=rule))


def _rest_after(stop: AgentInactivityTimeoutError, *, worked_ms: int) -> tuple[str, int]:
    clock = FakeClock(start=1_000.0)
    controller = RecoveryController(options=RecoveryControllerOptions(clock=clock))
    controller.finalize_attempt(
        _PHASE,
        _AGENT,
        facts=AttemptFacts(event_kinds=("output_line",), liveness_observed=True),
        attempt_failed=True,
        exc=stop,
        attempt_duration_ms=worked_ms,
    )
    status = controller.agent_eligibility(_PHASE, _AGENT)
    assert isinstance(status, Cooldown)
    return status.reason, status.until_ms - int(clock.monotonic() * 1000)


def test_an_agent_stopped_at_the_waiting_limit_is_not_said_to_have_no_output(
    logged: list[str],
) -> None:
    stop = _stop(WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG)

    reason, _rest_ms = _rest_after(stop, worked_ms=4_171_904)

    assert reason == "waiting_limit"
    assert any("cooldown_decision" in line and "reason=waiting_limit " in line for line in logged)
    assert not any("no_output" in line for line in logged)
    assert "no_output" not in how_the_attempt_ended(stop, reason)


@pytest.mark.parametrize(("worked_ms", "rest_ms"), [(1_000, 10_000), (4_171_904, 4_171_904)])
def test_the_rest_after_the_waiting_limit_is_as_long_as_before(
    worked_ms: int, rest_ms: int
) -> None:
    stop = _stop(WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG)

    assert _rest_after(stop, worked_ms=worked_ms)[1] == rest_ms


def test_an_agent_without_any_output_keeps_its_reason() -> None:
    stop = _stop(WatchdogFireReason.NO_OUTPUT_AT_START)

    assert _rest_after(stop, worked_ms=1_000)[0] == "no_output_at_start"


def test_the_reason_does_not_come_from_the_text() -> None:
    stop = _stop(WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG)
    stop.args = ("any other words",)
    stop.stderr = "any other words"

    assert _rest_after(stop, worked_ms=1_000)[0] == "waiting_limit"
    failure = FailureClassifier().classify(
        stop, phase=_PHASE, agent=_AGENT, connectivity_state="online"
    )
    assert str(failure.unavailability_reason) == "waiting_limit"
