from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from ralph.config.enums import Verbosity
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.phases.commit_review import (
    CommitReviewApproved,
    CommitReviewGateFailed,
    CommitReviewRejected,
)
from ralph.pipeline.events import (
    AgentFailureEvent,
    AnalysisDecisionEvent,
    PhaseFailureEvent,
    PipelineEvent,
    PublicationGateFailed,
)
from ralph.pipeline.gate_ending import GateEnding
from ralph.pipeline.phase_transition import (
    emit_phase_transition_if_changed,
    record_phase_exit,
    record_phase_transition_metadata,
)
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_phase_that_did_its_work_is_completed": (
        "the rejected review moved to the phases that are not called completed: the work went "
        "back to development, so a check mark and completed told the user the opposite"
    ),
}

_POLICY = load_policy(Path(__file__).parents[2] / "ralph" / "policy" / "defaults").pipeline
_DEVELOPMENT_LIMIT = "development timebox reached 4200s (elapsed 5015s)"
_CYCLE_LIMIT = "cycle timebox reached 36000s (elapsed 36001s)"


def _close(
    before: PipelineState,
    after: PipelineState,
    event: object | None = None,
    outcome: str | None = None,
) -> str:
    stream = StringIO()
    console = Console(file=stream, force_terminal=False, width=200, color_system=None)
    display = ParallelDisplay(make_display_context(console=console, env={}))
    display.begin_phase(before.phase)
    if outcome is not None:
        display.record_artifact_outcome(outcome)
    if event is not None:
        record_phase_transition_metadata(display, before, event, after, _POLICY)
    record_phase_exit(display, before, after, None, _POLICY)
    emit_phase_transition_if_changed(
        display, before.phase, after, verbosity=Verbosity.VERBOSE, pipeline_policy=_POLICY
    )
    return stream.getvalue()


def _state(phase: str, **fields: object) -> PipelineState:
    return PipelineState(phase=phase).copy_with(**fields)


_DEVELOPMENT = _state("development")
_REVIEW = _state("development_commit_review")
_COMMIT = _state("development_commit")
_ANALYSIS = _state("development_analysis")
_FAILED = _state("failed_terminal", last_error="agent failed")
_AGENT_FAILURE = AgentFailureEvent(phase="development", agent="pi/minimax")


@pytest.mark.parametrize(
    ("before", "after", "event", "word"),
    [
        pytest.param(
            _DEVELOPMENT,
            _state("development_commit_review", dev_timebox_redirect_reason=_DEVELOPMENT_LIMIT),
            _AGENT_FAILURE,
            "time limit reached, no result",
            id="agent-failed-after-the-development-limit",
        ),
        pytest.param(
            _DEVELOPMENT,
            _state("development_commit_review", dev_timebox_redirect_reason=_DEVELOPMENT_LIMIT),
            None,
            "time limit reached, no result",
            id="limit-found-expired-before-the-next-attempt",
        ),
        pytest.param(
            _ANALYSIS,
            _state("development_final_commit_review", cycle_timebox_redirects=1),
            PipelineEvent.AGENT_FAILURE,
            "time limit reached, no result",
            id="agent-failed-after-the-cycle-limit",
        ),
        pytest.param(_DEVELOPMENT, _FAILED, _AGENT_FAILURE, "failed", id="agent-failure"),
        pytest.param(
            _DEVELOPMENT,
            _FAILED,
            PhaseFailureEvent(phase="development", reason="no receipt", recoverable=True),
            "failed",
            id="phase-failure",
        ),
        pytest.param(_DEVELOPMENT, _FAILED, None, "failed", id="crash-to-the-failed-route"),
        pytest.param(
            _DEVELOPMENT,
            _state("planning", last_error="plan missing"),
            None,
            "failed",
            id="missing-plan",
        ),
        pytest.param(_COMMIT, _FAILED, PipelineEvent.COMMIT_FAILURE, "failed", id="commit-failure"),
        pytest.param(
            _REVIEW, _FAILED, CommitReviewGateFailed(detail="tree"), "failed", id="review-gate"
        ),
        pytest.param(
            _COMMIT,
            _DEVELOPMENT,
            PublicationGateFailed(phase="development_commit", detail="verify is red"),
            "landed, publication gate red",
            id="red-publication-gate",
        ),
        pytest.param(
            _COMMIT,
            _DEVELOPMENT,
            PublicationGateFailed(
                phase="development_commit", detail="no verdict", ending=GateEnding.TIMED_OUT
            ),
            "landed, publication gate timed out",
            id="timed-out-publication-gate",
        ),
        pytest.param(
            _REVIEW,
            _DEVELOPMENT,
            CommitReviewRejected(reason="bug", ref="r"),
            "sent back",
            id="rejected",
        ),
        pytest.param(_COMMIT, _ANALYSIS, PipelineEvent.COMMIT_SKIPPED, "skipped", id="no-commit"),
        pytest.param(
            _ANALYSIS,
            _state("development_final_commit_review"),
            PipelineEvent.PHASE_ADVANCE,
            "skipped",
            id="analysis-cap",
        ),
        pytest.param(_FAILED, _DEVELOPMENT, None, "recovering", id="leaving-the-failed-route"),
    ],
)
def test_a_phase_without_a_delivered_result_is_not_called_completed(
    before: PipelineState, after: PipelineState, event: object | None, word: str
) -> None:
    output = _close(before, after, event)

    assert f"exit={word} (" in output
    assert f"→ {word}" in output
    assert "completed" not in output
    assert "✓" not in output


@pytest.mark.parametrize(
    ("before", "after", "event"),
    [
        pytest.param(_REVIEW, _COMMIT, CommitReviewApproved(tree_sha="abc"), id="approved"),
        pytest.param(
            _ANALYSIS,
            _DEVELOPMENT,
            AnalysisDecisionEvent(phase="development_analysis", decision="request_changes"),
            id="analysis-loops-back",
        ),
        pytest.param(
            _DEVELOPMENT,
            _state("development_commit_review", dev_timebox_redirect_reason=_DEVELOPMENT_LIMIT),
            PipelineEvent.AGENT_SUCCESS,
            id="delivered-after-the-limit",
        ),
        pytest.param(
            _state("development", dev_timebox_redirect_reason=_DEVELOPMENT_LIMIT),
            _state("development_commit_review", dev_timebox_redirect_reason=_DEVELOPMENT_LIMIT),
            None,
            id="parallel-workers-after-an-older-limit",
        ),
    ],
)
def test_a_phase_that_did_its_work_is_completed(
    before: PipelineState, after: PipelineState, event: object | None
) -> None:
    output = _close(before, after, event)

    assert "exit=completed (" in output
    assert "✓" in output


def test_a_red_gate_after_the_landing_is_a_warning_and_not_a_failure() -> None:
    output = _close(
        _COMMIT,
        _DEVELOPMENT,
        PublicationGateFailed(phase="development_commit", detail="verify is red"),
        "sha=abc",
    )

    assert "⚠ Development Commit" in output
    assert "failed" not in output


def test_a_rejection_names_its_reason_and_is_neither_done_nor_failed() -> None:
    note = "1 file too large: demo.glb (1,072,284 bytes), limit 1,000,000 bytes"
    output = _close(
        _REVIEW, _DEVELOPMENT, CommitReviewRejected(reason="long text", ref="r", note=note)
    )

    assert "↩ Development Commit Review" in output
    assert note in output
    assert "long text" not in output
    assert "failed" not in output


def test_a_rejection_without_a_known_reason_says_so() -> None:
    output = _close(_REVIEW, _DEVELOPMENT, CommitReviewRejected(reason="bug", ref="r"))

    assert "no reason was recorded" in output


@pytest.mark.parametrize("ending", [ending for ending in GateEnding if ending != "passed"])
def test_every_gate_without_a_pass_after_the_landing_is_a_warning(
    ending: GateEnding,
) -> None:
    output = _close(
        _COMMIT,
        _DEVELOPMENT,
        PublicationGateFailed(phase="development_commit", detail="no pass", ending=ending),
        "sha=abc",
    )

    assert "⚠ Development Commit" in output
    assert f"exit=landed, publication gate {ending} (" in output
    assert "exit=failed" not in output
    assert "✓" not in output


def test_a_delivered_artifact_is_produced() -> None:
    output = _close(_DEVELOPMENT, _REVIEW, PipelineEvent.AGENT_SUCCESS, "result produced — PASS")

    assert "exit=produced (" in output
    assert "✓" in output


def test_an_outcome_graded_as_no_artifact_is_not_produced() -> None:
    output = _close(
        _DEVELOPMENT,
        _REVIEW,
        PipelineEvent.AGENT_SUCCESS,
        "no result artifact — FAILED (no artifact) — no receipt for 'development_result'",
    )

    assert "exit=no artifact (" in output
    assert "✓" not in output


def test_the_way_out_of_one_phase_is_not_shown_for_a_later_one() -> None:
    stream = StringIO()
    console = Console(file=stream, force_terminal=False, width=200, color_system=None)
    display = ParallelDisplay(make_display_context(console=console, env={}))
    for before, after, event in (
        (_DEVELOPMENT, _FAILED, _AGENT_FAILURE),
        (_FAILED, _DEVELOPMENT, None),
        (_DEVELOPMENT, _REVIEW, PipelineEvent.AGENT_SUCCESS),
    ):
        display.begin_phase(before.phase)
        record_phase_exit(display, before, after, event, _POLICY)
        emit_phase_transition_if_changed(
            display, before.phase, after, verbosity=Verbosity.VERBOSE, pipeline_policy=_POLICY
        )
    closes = [line for line in stream.getvalue().splitlines() if "exit=" in line]

    assert ["exit=failed" in line for line in closes] == [True, False, False]
    assert "exit=recovering" in closes[1]
    assert "exit=completed" in closes[2]
