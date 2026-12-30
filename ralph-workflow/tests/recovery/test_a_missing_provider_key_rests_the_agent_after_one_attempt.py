from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import strategy_for_transport
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    AgentInvocationError,
    CompletionCheckOptions,
    attempt_facts_for_failure,
    check_process_result,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.recovery.agent_failure_ledger import Cooldown
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.unavailability_reason import UnavailabilityReason
from tests.fake_handle import _FakeHandle

if TYPE_CHECKING:
    from pathlib import Path

_PHASE = "development_analysis"
_CODEX = "codex/gpt-6.2-sol[effort=medium]"
_MISSING_KEY = "Missing environment variable: `EXAMPLE_PROXY_API_KEY`."


def _codex_failure(tmp_path: Path, frames: list[dict[str, object]]) -> AgentInvocationError:
    options = CompletionCheckOptions(
        execution_strategy=strategy_for_transport(AgentTransport.CODEX),
        workspace_path=tmp_path,
        policy=TimeoutPolicy(idle_timeout_seconds=None, parent_exit_grace_seconds=0.0),
    )
    with pytest.raises(AgentInvocationError) as raised:
        check_process_result(
            _FakeHandle(returncode=1), "codex", [json.dumps(frame) for frame in frames], options
        )
    return raised.value


def _controller_after(tmp_path: Path, frames: list[dict[str, object]]) -> RecoveryController:
    controller = RecoveryController(options=RecoveryControllerOptions(clock=FakeClock(start=0.0)))
    controller.register_phase_chain(_PHASE, [_CODEX, "claude"])
    failure = _codex_failure(tmp_path, frames)
    facts = attempt_facts_for_failure(failure)
    controller.finalize_attempt(
        _PHASE,
        _CODEX,
        facts=facts,
        attempt_failed=True,
        typed_signal=facts.typed_signal,
        exc=failure,
    )
    return controller


def test_one_missing_key_refusal_rests_the_agent_for_its_credentials(tmp_path: Path) -> None:
    controller = _controller_after(
        tmp_path,
        [
            {"type": "turn.started"},
            {"type": "error", "message": _MISSING_KEY},
            {"type": "turn.failed", "error": {"message": _MISSING_KEY}},
        ],
    )

    status = controller.agent_eligibility(_PHASE, _CODEX)
    assert isinstance(status, Cooldown)
    assert status.reason == str(UnavailabilityReason.AUTH_CONFIG)


def test_an_agent_quoting_the_message_is_not_a_credential_failure(tmp_path: Path) -> None:
    controller = _controller_after(
        tmp_path,
        [
            {"type": "turn.started"},
            {
                "type": "item.completed",
                "item": {"id": "item_1", "type": "agent_message", "text": _MISSING_KEY},
            },
            {"type": "turn.failed", "error": {"message": "stream closed"}},
        ],
    )

    status = controller.agent_eligibility(_PHASE, _CODEX)
    assert not (
        isinstance(status, Cooldown) and status.reason == str(UnavailabilityReason.AUTH_CONFIG)
    )
