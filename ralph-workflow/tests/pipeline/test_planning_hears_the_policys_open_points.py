from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.policy.loader import cached_default_policy_bundle
from ralph.project_policy import open_points
from ralph.project_policy.analysis_decision import AnalysisDecision
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

_POINT = (
    "Criterion: `make size` counts match branches. Expected observation: exit 1. "
    "Verdict: not met. Evidence: ten branches, exit 0. Location: tools/audit.py:140."
)


def _prompt(root: Path, phase: str, drain: SessionDrain) -> str:
    policy = cached_default_policy_bundle()
    workspace = FsWorkspace(root)
    workspace.write("PROMPT.md", "implement the feature")
    workspace.write(".agent/PLAN.md", "# Plan\n")
    workspace.write(".agent/artifacts/plan.md", "# Plan\n")
    path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase=phase,
            workspace=workspace,
            pipeline_policy=policy.pipeline,
            session_caps=SessionCapabilities.defaults_for_drain(drain),
            workspace_root=root,
        ),
        PromptPhaseOptions(artifacts_policy=policy.artifacts),
    )
    return workspace.read(path)


def test_both_planning_prompts_name_the_open_points(tmp_path: Path) -> None:
    heading = "OPEN POINTS IN THE POLICY'S GUARD RAILS"
    phases = (("planning", SessionDrain.PLANNING), ("planning_analysis", SessionDrain.ANALYSIS))
    assert all(heading not in _prompt(tmp_path, *phase) for phase in phases)
    open_points.record_review(
        FsWorkspace(tmp_path),
        AnalysisDecision(status="open_points", open_points=[_POINT]),
        tree="",
        decision_text="x",
    )

    planner, review = (_prompt(tmp_path, *phase) for phase in phases)

    for prompt in (planner, review):
        assert heading in prompt
        assert "[OP-1] `make size` counts match branches" in prompt
    assert "is not out of scope because of it" in review
    assert "is not out of scope because of it" not in planner
