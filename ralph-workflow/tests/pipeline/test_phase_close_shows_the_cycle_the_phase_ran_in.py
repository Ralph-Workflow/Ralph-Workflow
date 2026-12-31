from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from ralph.config.enums import Verbosity
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline.events import AnalysisDecisionEvent, PipelineEvent
from ralph.pipeline.phase_transition import (
    emit_phase_transition_if_changed,
    record_phase_transition_metadata,
)
from ralph.pipeline.reducer import reduce
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy

_POLICY = load_policy(Path(__file__).parents[2] / "ralph" / "policy" / "defaults").pipeline


def _close(before: PipelineState, event: object) -> tuple[str, PipelineState]:
    after, _effects = reduce(before, event, _POLICY)
    stream = StringIO()
    console = Console(file=stream, force_terminal=False, width=200, color_system=None)
    display = ParallelDisplay(make_display_context(console=console, env={}))
    display.begin_phase(before.phase)
    record_phase_transition_metadata(display, before, event, after, _POLICY)
    emit_phase_transition_if_changed(
        display, before.phase, after, verbosity=Verbosity.VERBOSE, pipeline_policy=_POLICY
    )
    return stream.getvalue(), after


@pytest.mark.parametrize("completed", [8, 19])
@pytest.mark.parametrize("event", [PipelineEvent.COMMIT_SUCCESS, PipelineEvent.COMMIT_SKIPPED])
def test_the_commit_that_ends_a_cycle_is_closed_with_the_number_of_that_cycle(
    completed: int, event: PipelineEvent
) -> None:
    before = PipelineState(
        phase="development_final_commit",
        budget_caps={"iteration": 20},
        outer_progress={"iteration": completed},
    )

    output, after = _close(before, event)

    assert after.get_outer_progress("iteration") == completed + 1
    assert output.count(f"Cycle {completed + 1}/20") == 2
    assert f"Cycle {completed + 2}/20" not in output


def test_an_analysis_is_closed_with_the_number_of_its_own_round() -> None:
    before = PipelineState(
        phase="development_analysis",
        budget_caps={"iteration": 20},
        loop_iterations={"development_analysis_iteration": 2},
    )
    event = AnalysisDecisionEvent(phase="development_analysis", decision="request_changes")

    output, after = _close(before, event)

    assert after.phase == "development"
    assert "iter 2/5" in output
    assert "iter 3/5" not in output
