from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from ralph.agents.answer_cut_off import last_answer_cut_off
from ralph.agents.completion_signals import CompletionSignals
from ralph.agents.execution_state import OpenCodeExecutionStrategy
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    AgentInactivityTimeoutError,
    CompletionCheckOptions,
    OpenCodeResumableExitError,
    check_process_result,
)
from ralph.agents.parsers.opencode import OpenCodeParser
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport, Verbosity
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.display.raw_overflow import raw_log_path_for, raw_log_unit_id_for
from ralph.phases.required_artifacts import RequiredArtifact
from ralph.pipeline import phase_agent_handler
from ralph.pipeline.agent_retry_decision import resolve_retry_intent
from ralph.pipeline.effect_executor import PiContextExhaustedExitError
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.lead_resume_note import lead_resume_note
from ralph.recovery.attempt_outcome import AttemptOutcome
from ralph.recovery.attempt_outcome_kind import AttemptOutcomeKind
from ralph.recovery.failure_category import FailureCategory
from ralph.recovery.failure_classifier import FailureClassifier
from ralph.recovery.unavailability_reason import UnavailabilityReason
from ralph.workspace.fs import FsWorkspace
from tests.fake_handle import _FakeHandle

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_SESSION = "ses_lead"
_CUT = "the model's answer was cut off at its output limit"
_PLAN = RequiredArtifact(
    phase="planning",
    artifact_type="plan",
    artifact_path=".agent/artifacts/plan.md",
    markdown_path=None,
    normalizer=None,
    artifact_required=True,
)


def _event(kind: str, **part: object) -> str:
    return json.dumps({"type": kind, "sessionID": _SESSION, "part": part})


def _finish(reason: str, output: int = 32000, reasoning: int = 0) -> str:
    return _event("step_finish", reason=reason, tokens={"output": output, "reasoning": reasoning})


@pytest.mark.parametrize(
    ("lines", "named"),
    [
        ([_finish("length")], f"{_CUT} after 32000 tokens"),
        ([_finish("length", 1, 31999)], f"{_CUT} after 32000 tokens"),
        ([_finish("length", 64000), "not json", "[]"], f"{_CUT} after 64000 tokens"),
        ([_event("step_finish", reason="length")], _CUT),
        ([_finish("stop")], None),
        ([_finish("length"), _event("step_start"), _finish("tool-calls")], None),
        ([_finish("length"), _event("step_start")], None),
        (['{"type": "step_finish", "part": "odd"}'], None),
        ([], None),
    ],
)
def test_only_the_last_step_says_whether_the_answer_was_cut_off(
    lines: list[str], named: str | None
) -> None:
    cut_off = last_answer_cut_off(lines)

    assert (cut_off.text if cut_off else None) == named


def _ended_lead(tmp_path: Path, output: list[str]) -> OpenCodeResumableExitError:
    with pytest.raises(OpenCodeResumableExitError) as raised:
        check_process_result(
            _FakeHandle(has_descendants=False),
            "opencode",
            output,
            CompletionCheckOptions(
                execution_strategy=OpenCodeExecutionStrategy(label_scope="run-1"),
                workspace_path=tmp_path,
                required_artifact=_PLAN,
                policy=TimeoutPolicy(idle_timeout_seconds=None, parent_exit_grace_seconds=1.0),
                evaluate_completion_fn=lambda *_args, **_kwargs: CompletionSignals(
                    False, False, ()
                ),
            ),
            _clock=FakeClock(),
        )
    return raised.value


def test_the_failure_names_the_cut_off_and_the_agent_keeps_its_session(tmp_path: Path) -> None:
    failure = _ended_lead(tmp_path, [_event("step_start"), _finish("length")])

    assert f"{_CUT} after 32000 tokens" in str(failure)
    classified = FailureClassifier().classify(
        failure, phase="planning", agent="opencode", connectivity_state="online"
    )
    assert classified.category is FailureCategory.AGENT
    assert classified.unavailability_reason is None
    intent = resolve_retry_intent(
        AttemptOutcome(
            kind=AttemptOutcomeKind.UNKNOWN, issuer=None, verdict=None, reason=str(failure)
        ),
        phase="planning",
        agent="opencode",
        session_id=None,
        inactivity_error_type=AgentInactivityTimeoutError,
        exc=failure,
        resumed_session_id=None,
    )
    assert intent is not None
    assert (intent.action, intent.session_id) == ("resume", _SESSION)
    assert intent.skip_same_agent_retries is False


def test_a_lead_that_ended_by_itself_is_not_called_cut_off(tmp_path: Path) -> None:
    assert "cut off" not in str(_ended_lead(tmp_path, [_event("step_start"), _finish("stop")]))


def test_a_submission_cut_off_in_the_middle_shows_the_reason() -> None:
    broken_call = _event(
        "tool_use",
        tool="invalid",
        callID="call_1",
        state={
            "status": "completed",
            "input": {"tool": "ralph_ralph_submit_md_artifact", "error": "JSON parsing failed"},
        },
    )

    shown = list(OpenCodeParser().parse(iter([broken_call, _finish("length")])))

    assert [line.content for line in shown if line.type == "error"] == [
        "JSON parsing failed",
        f"{_CUT} after 32000 tokens",
    ]
    assert not [
        line for line in OpenCodeParser().parse(iter([_finish("stop")])) if line.type == "error"
    ]


def test_the_continued_lead_hears_the_reason_and_the_way_out() -> None:
    note = lead_resume_note([_event("step_start"), _finish("length")], ())

    assert f"{_CUT} after 32000 tokens" in note
    assert "shorter steps" in note
    assert "`ralph_ralph_stage_md_artifact`" in note
    assert "`ralph_ralph_finalize_md_artifact`" in note
    assert lead_resume_note([_finish("stop")], ()) == ""


def test_the_note_leaves_the_title_of_a_subagent_as_it_is() -> None:
    title = "check ralph_submit_md_artifact"

    note = lead_resume_note([_finish("length")], (title,))

    assert f'"{title}"' in note


class _RecordingDisplay:
    def __init__(self) -> None:
        self.shown: list[str] = []

    def __getattr__(self, _method: str) -> Callable[..., None]:
        return lambda *args, **_kwargs: self.shown.append(str(args[1]))


@pytest.mark.parametrize(("reason", "named"), [("length", True), ("stop", False)])
def test_the_phase_verdict_says_why_there_is_no_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str, named: bool
) -> None:
    config = AgentConfig(cmd="opencode", transport=AgentTransport.OPENCODE)
    transcript = raw_log_path_for(tmp_path, raw_log_unit_id_for(config), model=config.model)
    transcript.parent.mkdir(parents=True)
    transcript.write_text(f"{_event('step_start')}\n{_finish(reason)}\n", encoding="utf-8")
    display = _RecordingDisplay()
    monkeypatch.setattr(
        phase_agent_handler, "resolve_active_display", lambda *_args, **_kwargs: display
    )
    monkeypatch.setattr(
        phase_agent_handler, "resolve_phase_required_artifact", lambda *_args, **_kwargs: _PLAN
    )

    phase_agent_handler.render_phase_failure_report(
        InvokeAgentEffect(
            agent_name="glm", phase="planning", prompt_file="prompt.md", drain="planning"
        ),
        policy_bundle=SimpleNamespace(pipeline=object(), artifacts=object()),
        workspace=FsWorkspace(tmp_path),
        display=None,
        display_context=make_display_context(),
        verbosity=Verbosity.VERBOSE,
        run_id="cut-off-run",
        config=UnifiedConfig(agents={"glm": config}),
    )

    assert "FAILED (no artifact)" in display.shown[0]
    assert (f"{_CUT} after 32000 tokens" in display.shown[0]) is named


def test_pi_names_its_output_limit_and_is_still_treated_as_before() -> None:
    failure = PiContextExhaustedExitError("pi")

    assert "cut off at its output limit" in str(failure)
    classified = FailureClassifier().classify(
        failure, phase="planning", agent="pi", connectivity_state="online"
    )
    assert classified.unavailability_reason is UnavailabilityReason.CONTEXT_EXHAUSTED
