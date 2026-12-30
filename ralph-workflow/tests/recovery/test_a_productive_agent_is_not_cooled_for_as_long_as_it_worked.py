from __future__ import annotations

import pytest

from ralph.agents.invoke import QuotaExhaustedError
from ralph.agents.timeout_clock import FakeClock
from ralph.recovery.attempt_facts import AttemptFacts
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.typed_signal import TypedSignal

_PHASE = "development"
_AGENT = "pi/minimax/MiniMax-M3"
_WORKED_MS = 1_917_702
_REFUSAL = '{"type":"error","message":"429 rate limit exceeded(TPM) (1039)"}'


def _cooldown_after_refusal(*, workspace_changed: bool, refusal: str = _REFUSAL) -> int:
    controller = RecoveryController(options=RecoveryControllerOptions(clock=FakeClock(start=0.0)))
    controller.finalize_attempt(
        _PHASE,
        _AGENT,
        facts=AttemptFacts(artifact_valid=False, workspace_changed=workspace_changed),
        attempt_failed=True,
        typed_signal=TypedSignal(name="QuotaExhaustedError", provider_originated=True),
        exc=QuotaExhaustedError("pi", refusal, returncode=-15),
        attempt_duration_ms=_WORKED_MS,
    )
    return controller.earliest_available_wait_ms(_PHASE, [_AGENT])


def test_a_refusal_after_productive_work_cools_for_the_reason_delay() -> None:
    assert _cooldown_after_refusal(workspace_changed=True) == 60_000


def test_a_refusal_after_a_long_attempt_that_changed_nothing_keeps_the_longer_cooldown() -> None:
    assert _cooldown_after_refusal(workspace_changed=False) == _WORKED_MS


@pytest.mark.parametrize("workspace_changed", [True, False])
def test_a_reset_time_the_provider_states_is_always_respected(*, workspace_changed: bool) -> None:
    refusal = '{"type":"error","message":"429 quota exceeded (reset after 2h)"}'

    wait_ms = _cooldown_after_refusal(workspace_changed=workspace_changed, refusal=refusal)

    assert wait_ms == 7_200_000
