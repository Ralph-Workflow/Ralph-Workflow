from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from ralph.phases.commit_review import CommitReviewApproved
from ralph.phases.phase_timing_record import PhaseTimingRecord
from ralph.pipeline import progress
from ralph.pipeline.cycle_timing import RoutingTiming
from ralph.pipeline.events import (
    AnalysisDecisionEvent,
    ExecutionResultEvent,
    PipelineEvent,
    PublicationGateFailed,
)
from ralph.pipeline.publication_gate import (
    MAX_PUBLICATION_GATE_FAILURES,
    PublicationGateRun,
    check_publication_gate,
    publication_gate_feedback,
)
from ralph.pipeline.reducer import reduce
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle

if TYPE_CHECKING:
    from pathlib import Path

_COUNTER = "development_analysis_iteration"
_POLICY = cached_default_policy_bundle().pipeline
_CAP = _POLICY.loop_counters[_COUNTER].default_max
_RED = PublicationGateFailed(phase="development_commit", detail="Publication gate `make` failed")
_CHANGES = AnalysisDecisionEvent(phase="development_analysis", decision="request_changes")


_STARTED = PipelineState(phase="development", budget_caps={"iteration": 5})


def _developed(
    state: PipelineState, *, seconds: float = 1200.0, status: str = "completed"
) -> PipelineState:
    timing = PhaseTimingRecord(
        phase="development",
        iteration=0,
        started_at=0.0,
        elapsed=timedelta(seconds=seconds),
        elapsed_seconds=int(seconds),
    )
    state = state.copy_with(phase_timings=(*state.phase_timings, timing))
    state, _ = reduce(state, ExecutionResultEvent(phase="development", status=status), _POLICY)
    state, _ = reduce(state, CommitReviewApproved(tree_sha="d" * 40), _POLICY)
    assert state.phase == "development_commit"
    return state


def _red_round(state: PipelineState) -> PipelineState:
    state, _ = reduce(_developed(state), _RED, _POLICY)
    assert state.phase == "development"
    return state


def _green_round(state: PipelineState) -> PipelineState:
    state, _ = reduce(_developed(state), PipelineEvent.COMMIT_SUCCESS, _POLICY)
    return state


def _shown_analysis(state: PipelineState) -> int:
    assert state.phase == "development_analysis"
    return progress.AnalysisLoopCounter(
        progress.completed_analysis_passes(state, state.phase, _POLICY), _CAP
    ).display_iteration


def _changes_requested(state: PipelineState) -> PipelineState:
    state, _ = reduce(state, _CHANGES, _POLICY)
    assert state.phase == "development"
    return state


def _resumed(state: PipelineState) -> PipelineState:
    return PipelineState.model_validate_json(state.model_dump_json())


def test_the_repair_an_analysis_asked_for_is_reviewed_after_red_checks() -> None:
    state = _STARTED
    for _ in range(3):
        state = _red_round(state)
    state = _green_round(state)
    assert _shown_analysis(state) == 1
    state = _changes_requested(state)
    for _ in range(2):
        state = _red_round(state)

    assert _shown_analysis(_green_round(state)) == 2


def test_five_red_checks_in_a_row_leave_every_analysis() -> None:
    state = _STARTED
    for _ in range(MAX_PUBLICATION_GATE_FAILURES):
        state = _red_round(state)

    assert _shown_analysis(_green_round(state)) == 1


def test_red_checks_between_the_analyses_keep_the_limit_of_analyses() -> None:
    state = _STARTED
    shown = []
    for _ in range(_CAP):
        state = _green_round(_red_round(state))
        shown.append(_shown_analysis(state))
        state = _changes_requested(state)

    last = _green_round(_red_round(state))

    assert shown == list(range(1, _CAP + 1))
    assert last.phase == "development_final_commit_review"


def test_a_run_resumed_between_two_red_checks_goes_on_with_the_same_count() -> None:
    state = _changes_requested(_green_round(_resumed(_red_round(_STARTED))))
    state = _resumed(_red_round(_resumed(state)))

    assert _shown_analysis(_green_round(state)) == 2


@pytest.mark.parametrize(
    ("stored", "next_phase"),
    [
        pytest.param(3, "development_analysis", id="analyses-left"),
        pytest.param(_CAP, "development_final_commit_review", id="none-left"),
        pytest.param(_CAP + 2, "development_final_commit_review", id="above-the-limit"),
    ],
)
def test_a_state_file_with_a_count_raised_by_red_checks_still_ends_its_cycle(
    stored: int, next_phase: str
) -> None:
    state = _resumed(_STARTED.copy_with(loop_iterations={_COUNTER: stored}))

    assert _green_round(_red_round(state)).phase == next_phase


def test_short_rounds_are_reviewed_once_they_add_up_to_the_declared_time() -> None:
    first, _ = reduce(_developed(_STARTED, seconds=500.0), _RED, _POLICY)
    alone, _ = reduce(_developed(_STARTED, seconds=500.0), PipelineEvent.COMMIT_SUCCESS, _POLICY)
    together, _ = reduce(_developed(first, seconds=500.0), PipelineEvent.COMMIT_SUCCESS, _POLICY)

    assert alone.phase == "development_final_commit_review"
    assert _shown_analysis(together) == 1


def test_a_red_check_after_the_time_of_the_cycle_starts_no_development() -> None:
    limit = 36_000.0
    state = _STARTED.copy_with(cycle_timebox_active=True, cycle_timebox_consumed_seconds=limit)

    routed, _ = reduce(
        _developed(state), _RED, _POLICY, routing_timing=RoutingTiming(total_elapsed_seconds=limit)
    )

    assert routed.phase == "development_final_commit_review"


def test_checks_that_are_red_whenever_they_may_be_still_reach_the_final_commit(
    tmp_path: Path,
) -> None:
    policy_file = tmp_path / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy_file.parent.mkdir(parents=True)
    policy_file.write_text("RALPH-FACT: authoritative_verify_command: `make`\n", encoding="utf-8")
    trees = iter(f"{number:040x}" for number in range(1, 1000))

    def sent_back(exit_code: int) -> bool:
        tree = next(trees)
        check_publication_gate(
            tmp_path,
            "HEAD",
            runner=lambda *_: PublicationGateRun(exit_code, "lint failed\n", timed_out=False),
            tree_of=lambda *_: tree,
        )
        return publication_gate_feedback(tmp_path, _POLICY, "development_commit") is not None

    assert not sent_back(0)
    state = _STARTED
    rounds = 0
    red_in_a_row = 0
    while state.phase == "development":
        rounds += 1
        goes_back = sent_back(0 if red_in_a_row == MAX_PUBLICATION_GATE_FAILURES else 1)
        if goes_back:
            red_in_a_row += 1
            state = _red_round(state)
            continue
        red_in_a_row = 0
        state = _green_round(state)
        if state.phase == "development_analysis":
            state = _changes_requested(state)

    assert state.phase == "development_final_commit_review"
    assert rounds == (_CAP + 1) * (MAX_PUBLICATION_GATE_FAILURES + 1)
