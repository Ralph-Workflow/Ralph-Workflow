from __future__ import annotations

from pathlib import Path

import pytest

from ralph.pipeline.effect_router import determine_effect_from_policy
from ralph.pipeline.effects import ExhaustedAnalysisPhaseAdvanceEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.reducer import reduce as reducer_reduce
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.workspace.scope import WorkspaceScope

pytestmark = pytest.mark.timeout_seconds(5)

_POLICY = load_policy(Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults")
_FIELD = "development_analysis_iteration"
_CAP = _POLICY.pipeline.loop_counters[_FIELD].default_max


def _after_committing_a_partial_result(completed_passes: int) -> PipelineState:
    committing = PipelineState(
        phase="development_commit",
        last_execution_result_status="partial",
        loop_iterations={_FIELD: completed_passes},
    )
    state, _ = reducer_reduce(committing, PipelineEvent.COMMIT_SUCCESS, _POLICY.pipeline)
    return state


@pytest.mark.parametrize("completed_passes", range(_CAP))
def test_every_analysis_pass_up_to_the_cap_runs(tmp_path: Path, completed_passes: int) -> None:
    state = _after_committing_a_partial_result(completed_passes)

    effect = determine_effect_from_policy(state, _POLICY, WorkspaceScope(tmp_path))

    assert state.phase == "development_analysis"
    assert not isinstance(effect, ExhaustedAnalysisPhaseAdvanceEffect)


def test_a_pass_beyond_the_cap_goes_straight_to_the_final_commit_review() -> None:
    state = _after_committing_a_partial_result(_CAP)

    assert state.phase == "development_final_commit_review"
