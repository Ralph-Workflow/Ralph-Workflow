from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.idle_watchdog import WatchdogFireReason
from ralph.agents.invoke import AgentInactivityTimeoutError, InactivityTimeoutOpts
from ralph.agents.timeout_clock import FakeClock
from ralph.config.models import AgentConfig
from ralph.pipeline.conflict_resolution.graph import PHASE_RESOLUTION
from ralph.recovery.attempt_facts import AttemptFacts, TerminationIssuer, TerminationRecord
from ralph.recovery.canary_probe import ProbeOutcome, ProbeResult
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.dead_agent_probe import (
    PROBE_REASON_BUDGET_EXHAUSTED,
    build_dead_agent_probe_runner,
)
from ralph.recovery.probe_allowance import one_probe_allowance_per_run
from ralph.recovery.typed_signal import TypedSignal
from ralph.recovery.unavailability_reason import UnavailabilityReason

if TYPE_CHECKING:
    from collections.abc import Callable

_PHASE = "development"
_AGENT = "claude"
_CRASH = RuntimeError("the agent program ended")
_QUOTA = TypedSignal("QuotaExhaustedError", provider_originated=True, agent_initiated=True)


class _Probes:
    def __init__(self, outcome: ProbeOutcome = ProbeOutcome.FAILED_REPRODUCING_NO_WORK) -> None:
        self.asked: list[str] = []
        self._outcome = outcome

    def __call__(self, config: AgentConfig) -> ProbeResult:
        self.asked.append(config.cmd)
        return ProbeResult(outcome=self._outcome, detail="scripted")

    def runner(self) -> Callable[[str, str], ProbeResult | None]:
        return build_dead_agent_probe_runner(lambda name: AgentConfig(cmd=name), self)

    def controller(self) -> RecoveryController:
        return RecoveryController(
            options=RecoveryControllerOptions(
                clock=FakeClock(start=0.0), dead_agent_probe_runner=self.runner()
            )
        )


def _reason(controller: RecoveryController) -> object:
    reasons = controller.unavailability_store.snapshot().get("unavailability_reasons", {})
    assert isinstance(reasons, dict)
    return reasons.get(_AGENT)


@pytest.mark.parametrize("phase", [_PHASE, PHASE_RESOLUTION])
@pytest.mark.parametrize(
    "facts",
    [
        AttemptFacts(workspace_changed=True),
        AttemptFacts(tool_calls=("Edit",)),
        AttemptFacts(
            termination=TerminationRecord.create(
                TerminationIssuer.SUPERVISOR_IDLE, observed_returncode=-15, reported_returncode=-15
            )
        ),
    ],
    ids=["changed files", "used a tool", "stopped by Ralph Workflow"],
)
def test_an_agent_that_is_cleared_is_not_probed(phase: str, facts: AttemptFacts) -> None:
    probes = _Probes()
    controller = probes.controller()

    controller.finalize_attempt(phase, _AGENT, facts=facts, attempt_failed=True, exc=_CRASH)

    assert probes.asked == []
    assert _reason(controller) is None


def test_a_clear_provider_signal_cools_the_agent_without_a_probe() -> None:
    probes = _Probes(ProbeOutcome.PASSED)
    controller = probes.controller()

    controller.finalize_attempt(
        _PHASE, _AGENT, facts=AttemptFacts(typed_signal=_QUOTA), attempt_failed=True
    )

    assert probes.asked == []
    assert not controller.agent_eligibility(_PHASE, _AGENT).is_eligible


@pytest.mark.parametrize("phase", [_PHASE, PHASE_RESOLUTION])
def test_an_agent_that_did_nothing_is_probed_and_cooled(phase: str) -> None:
    probes = _Probes()
    controller = probes.controller()

    controller.finalize_attempt(
        phase,
        _AGENT,
        facts=AttemptFacts(workspace_changed=False),
        attempt_failed=True,
        exc=_CRASH,
    )

    assert probes.asked == [_AGENT]
    assert _reason(controller) == UnavailabilityReason.DEAD_AGENT_NO_PROGRESS


@pytest.mark.parametrize("outcome", list(ProbeOutcome))
def test_a_silent_conflict_agent_is_cooled_for_its_silence_whatever_the_probe_says(
    outcome: ProbeOutcome,
) -> None:
    controller = _Probes(outcome).controller()

    controller.finalize_attempt(
        PHASE_RESOLUTION,
        _AGENT,
        facts=AttemptFacts(),
        attempt_failed=True,
        exc=AgentInactivityTimeoutError(
            _AGENT, 30.0, opts=InactivityTimeoutOpts(reason=WatchdogFireReason.NO_OUTPUT_AT_START)
        ),
    )

    assert _reason(controller) == UnavailabilityReason.NO_OUTPUT_AT_START


def test_all_parts_of_one_run_share_three_probes() -> None:
    probes = _Probes()

    with one_probe_allowance_per_run():
        policy, main_loop = probes.runner(), probes.runner()
    results = [runner(_PHASE, _AGENT) for runner in (policy, policy, main_loop, main_loop)]
    another_run = probes.runner()(_PHASE, _AGENT)

    assert [result.reason if result else None for result in results] == [
        "",
        "",
        "",
        PROBE_REASON_BUDGET_EXHAUSTED,
    ]
    assert another_run is not None
    assert another_run.reason == ""
    assert len(probes.asked) == 4
