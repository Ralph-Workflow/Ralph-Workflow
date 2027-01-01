from __future__ import annotations

from pathlib import Path

from ralph.pipeline.runner import run_visual_capture_lifecycle
from ralph.visual.capture_lifecycle import CaptureLifecycle
from ralph.visual.capture_request import CaptureRequest
from ralph.visual.capture_set import CaptureSet
from ralph.visual.policy_facts import DEFAULT_THEMES, REQUIRED_STATES, Viewport

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_visual_lifecycle_regression_runner_retains_before_and_recaptures_after": "nothing read the pictures taken after development, so the lifecycle keeps the ones before it, runs the agent and returns its result",
}


def _capture_set(*, target: str, run_id: str) -> CaptureSet:
    request = CaptureRequest.build(
        target=target,
        viewports=(
            Viewport(name="narrow", width=375, height=812),
            Viewport(name="wide", width=1440, height=900),
        ),
        themes=DEFAULT_THEMES,
        states=REQUIRED_STATES,
    )
    return CaptureSet(target=target, cells=request.matrix, run_id=run_id)


def test_visual_lifecycle_regression_runner_retains_before_and_recaptures_after(
    tmp_path: Path,
) -> None:
    target = "checkout"
    before = _capture_set(target=target, run_id="capture-before")
    lifecycle = CaptureLifecycle(tmp_path, run_id="development-run", cycle_id="cycle-1")
    captures = iter((before,))

    result = run_visual_capture_lifecycle(
        lifecycle=lifecycle,
        target=target,
        matrix_key="a" * 64,
        design_capture_command="bin/capture --target={target}",
        capture=lambda: next(captures),
        invoke_agent=lambda: "agent result",
    )

    assert result == "agent result"
    assert next(captures, None) is None
    assert (
        lifecycle.require_before_set(target=target, matrix_key="a" * 64).cell_ids == before.cell_ids
    )
