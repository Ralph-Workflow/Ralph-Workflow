from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.agent_activity_kind import AgentActivityKind
from ralph.agents.timeout_clock import FakeClock
from ralph.pipeline.agent_entry_point import AgentEntryPoint
from ralph.pipeline.attempt_result import AttemptResult
from ralph.pipeline.conflict_resolution.session import ResolutionSession, invoke_resolution_agent
from ralph.pipeline.events import PipelineEvent
from ralph.recovery.agent_failure_ledger import AgentFailureLedger
from ralph.recovery.attempt_facts import AttemptFacts
from ralph.recovery.attempt_outcome import AttemptOutcome
from ralph.recovery.attempt_outcome_kind import AttemptOutcomeKind
from ralph.recovery.conflict_attempt_outcome import ConflictAttemptOutcome
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from tests._conflict_resolution_phase_parity_seams import _config, _policy_bundle

if TYPE_CHECKING:
    from pathlib import Path

_RAN_CARGO_TEST_UNTIL_THE_SESSION_CEILING = AttemptFacts(
    event_kinds=(
        AgentActivityKind.TOOL_USE.value,
        AgentActivityKind.TOOL_RESULT.value,
        AgentActivityKind.CHILD_PROCESS.value,
    ),
    tool_calls=("ctx_execute",),
    artifact_valid=False,
)


def _session_after_attempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, facts: AttemptFacts
) -> ResolutionSession:
    clock = FakeClock()
    ledger = AgentFailureLedger(clock=clock)
    session = ResolutionSession(
        ledger=ledger,
        recovery_controller=RecoveryController(
            ledger=ledger, options=RecoveryControllerOptions(clock=clock)
        ),
    )

    def _runner(**_kwargs: object) -> AttemptResult:
        outcome = AttemptOutcome(AttemptOutcomeKind.UNKNOWN, None, None, "session ceiling")
        return AttemptResult(PipelineEvent.AGENT_FAILURE, facts, outcome, ((1, outcome),))

    monkeypatch.setattr(
        "ralph.pipeline.conflict_resolution.session.registered_runners",
        lambda: {AgentEntryPoint.CONFLICT_RESOLUTION: _runner},
    )
    prompt = tmp_path / "prompt.md"
    prompt.write_text("resolve\n", encoding="utf-8")
    invoke_resolution_agent(
        agent_name="minimax",
        prompt_path=prompt,
        config=_config(),
        workspace_scope=None,
        policy_bundle=_policy_bundle(),
        display=None,
        display_context=None,
        session=session,
    )
    return session


def test_an_attempt_whose_facts_show_tool_work_is_not_recorded_as_no_activity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _session_after_attempt(
        monkeypatch, tmp_path, _RAN_CARGO_TEST_UNTIL_THE_SESSION_CEILING
    )

    assert session.last_attempt_outcome is not ConflictAttemptOutcome.NO_ACTIVITY
    assert session.last_attempt_saw_activity is True


def test_an_attempt_whose_facts_show_nothing_is_still_recorded_as_no_activity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _session_after_attempt(monkeypatch, tmp_path, AttemptFacts(artifact_valid=False))

    assert session.last_attempt_outcome is ConflictAttemptOutcome.NO_ACTIVITY
    assert session.last_attempt_saw_activity is False
