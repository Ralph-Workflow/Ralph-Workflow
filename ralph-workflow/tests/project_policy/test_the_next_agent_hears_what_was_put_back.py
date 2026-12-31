from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from git import Repo as GitRepo

from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline import checkpoint, runner
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import AnalysisDecisionEvent
from ralph.pipeline.run_loop import resolve_initial_state
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle
from ralph.project_policy import pin_measurement_facts
from ralph.project_policy.put_back_facts import PUT_BACK_PATH, put_back_for_analysis
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(8)]

_POLICY = "docs/ralph-workflow-policy/verification-policy.md"
_HEADING = "## POLICY LINES THAT RALPH WORKFLOW PUT BACK"
_FACT = "RALPH-FACT: verification_cost_floor: "
_FLOOR = f"{_FACT}RALPH-PENDING (assumed 2026-12-26); review trigger: a quiet host"
_FLOOR_WITH_JOBS = f"{_FACT}RALPH-PENDING make verify --jobs 4 (assumed 2026-12-26)"
_TIMING = "Dated gate-lane review: the canonical run exited 0 in 256.6s wall."
_NEW_TIMING = "Dated gate-lane review: the canonical run exited 0 in 431.6s wall."


@pytest.fixture
def policy(tmp_git_repo: Path) -> Path:
    path = tmp_git_repo / _POLICY
    path.parent.mkdir(parents=True)
    path.write_text(f"{_FLOOR}\n\n{_TIMING}\n", encoding="utf-8")
    with GitRepo(tmp_git_repo) as repo:
        repo.index.add([_POLICY])
        repo.index.commit("policy")
    path.write_text(f"{_FLOOR_WITH_JOBS}\n\n{_NEW_TIMING}\n", encoding="utf-8")
    return path


def _prompt(root: Path, phase: str, drain: SessionDrain) -> str:
    bundle = cached_default_policy_bundle()
    workspace = FsWorkspace(root)
    for name in ("PROMPT.md", ".agent/PLAN.md", ".agent/artifacts/plan.md"):
        workspace.write(name, "Do the work")
    return workspace.read(
        materialize_prompt_for_phase(
            PromptPhaseContext(
                phase=phase,
                workspace=workspace,
                pipeline_policy=bundle.pipeline,
                session_caps=SessionCapabilities.defaults_for_drain(drain),
                workspace_root=root,
            ),
            PromptPhaseOptions(artifacts_policy=bundle.artifacts),
        )
    )


def test_both_agents_hear_the_file_the_fact_the_reason_and_the_way_out(
    tmp_git_repo: Path, policy: Path
) -> None:
    pin_measurement_facts(tmp_git_repo)
    assert pin_measurement_facts(tmp_git_repo) == [], "the review looks twice"
    with GitRepo(tmp_git_repo) as repo:
        repo.git.commit("--allow-empty", "-m", "the rest of the work")

    development = _prompt(tmp_git_repo, "development", SessionDrain.DEVELOPMENT)
    analysis = _prompt(tmp_git_repo, "development_analysis", SessionDrain.ANALYSIS)

    for prompt in (development, analysis):
        notice = prompt.partition(_HEADING)[2]
        assert f"- `{_POLICY}`, `verification_cost_floor`. The edit was: {_FLOOR_WITH_JOBS}" in (
            notice
        )
        assert f"- `{_POLICY}`, a recorded run timing. The edit was: {_NEW_TIMING}" in notice
        assert "Development may not change a recorded budget" in notice
        assert "name a command without digits" in notice
    assert "say in your result what could not be changed" in development
    assert "Don't ask for an edit that would be put back again" in analysis


def test_a_line_that_was_changed_since_then_is_no_longer_named(
    tmp_git_repo: Path, policy: Path
) -> None:
    pin_measurement_facts(tmp_git_repo)
    policy.write_text(
        f"{_FLOOR.replace('RALPH-PENDING', 'RALPH-PENDING make verify')}\n\n{_TIMING}\n",
        encoding="utf-8",
    )
    assert pin_measurement_facts(tmp_git_repo) == []

    notice = put_back_for_analysis(tmp_git_repo)

    assert "verification_cost_floor" not in notice
    assert "a recorded run timing" in notice


def test_a_run_timing_alone_brings_no_advice_about_pending_facts(
    tmp_git_repo: Path, policy: Path
) -> None:
    policy.write_text(f"{_FLOOR}\n\n{_NEW_TIMING}\n", encoding="utf-8")
    pin_measurement_facts(tmp_git_repo)

    notice = put_back_for_analysis(tmp_git_repo)

    assert "a recorded run timing" in notice
    assert "RALPH-PENDING" not in notice


def test_only_lines_that_are_still_put_back_are_remembered(
    tmp_git_repo: Path, policy: Path
) -> None:
    pin_measurement_facts(tmp_git_repo)
    policy.write_text(f"{_FLOOR}\n\nNo review yet.\n", encoding="utf-8")
    with GitRepo(tmp_git_repo) as repo:
        repo.index.add([_POLICY])
        repo.index.commit("another cycle")
    policy.write_text(f"{_FLOOR_WITH_JOBS}\n\nNo review yet.\n", encoding="utf-8")
    pin_measurement_facts(tmp_git_repo)

    policy.write_text(f"{_FLOOR}\n\n{_TIMING}\n", encoding="utf-8")

    notice = put_back_for_analysis(tmp_git_repo)
    assert "verification_cost_floor" in notice
    assert "a recorded run timing" not in notice


@pytest.mark.parametrize("resumed", [True, False])
def test_a_resumed_run_keeps_the_note_and_a_new_run_starts_without_it(
    tmp_git_repo: Path, policy: Path, resumed: bool
) -> None:
    pin_measurement_facts(tmp_git_repo)

    resolve_initial_state(
        config=UnifiedConfig(),
        policy_bundle=cached_default_policy_bundle(),
        initial_state=PipelineState(phase="development") if resumed else None,
        counter_overrides=None,
        pipeline_deps=None,
        pro_hooks=None,
        state_factory=None,
        workspace_root=tmp_git_repo,
    )

    assert (_HEADING in put_back_for_analysis(tmp_git_repo)) is resumed


def test_nothing_put_back_means_no_notice(tmp_git_repo: Path) -> None:
    assert pin_measurement_facts(tmp_git_repo) == []
    assert _HEADING not in _prompt(tmp_git_repo, "development", SessionDrain.DEVELOPMENT)


@pytest.mark.parametrize("damaged", ["{", '{"a": 1}', '[["a"]]', "[1]"])
def test_a_damaged_note_stops_nobody(tmp_git_repo: Path, policy: Path, damaged: str) -> None:
    note = tmp_git_repo / PUT_BACK_PATH
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(damaged, encoding="utf-8")
    assert put_back_for_analysis(tmp_git_repo) == ""

    assert len(pin_measurement_facts(tmp_git_repo)) == 2
    assert _HEADING in put_back_for_analysis(tmp_git_repo)


def test_the_note_stays_until_an_analysis_accepts_the_work(
    tmp_git_repo: Path, policy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin_measurement_facts(tmp_git_repo)
    context = make_display_context()
    effect = InvokeAgentEffect(agent_name="a", phase="development_analysis", prompt_file="a.md")
    monkeypatch.setattr(checkpoint, "save", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "call_determine_effect_from_policy", lambda *_a, **_k: effect)

    def decide(decision: str) -> str:
        event = AnalysisDecisionEvent("development_analysis", decision)
        for name in ("invoke_execute_effect_with_optional_display", "phase_event_after_agent_run"):
            monkeypatch.setattr(runner, name, lambda *_a, **_k: event)
        runner.run_pipeline_step(
            state=PipelineState(phase="development_analysis"),
            policy_bundle=cached_default_policy_bundle(),
            workspace_scope=WorkspaceScope(tmp_git_repo),
            config=UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}}),
            display=ParallelDisplay(context),
            display_context=context,
            verbosity=Verbosity.QUIET,
            registry=MagicMock(),
            pipeline_subscriber=None,
            pipeline_deps=make_test_pipeline_deps(display_context=context),
            _cycle_sample_box=[None],
            _development_sample_box=[None],
        )
        return put_back_for_analysis(tmp_git_repo)

    assert _HEADING in decide("request_changes")
    assert decide("completed") == ""
