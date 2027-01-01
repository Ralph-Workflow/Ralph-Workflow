from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline import runner
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH
from ralph.workspace import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Callable

_DEFAULTS = Path(__file__).resolve().parents[2] / "ralph" / "policy" / "defaults"
_STARTED = 1000.0
_NOW = 50_000.0
_DESIGN_POLICY = (
    "# Design system\n\n"
    "RALPH-FACT: design_capture_command: make visual-capture\n"
    "RALPH-FACT: design_target: /\n"
    "RALPH-FACT: viewports: 375x812, 1440x900\n"
    "RALPH-FACT: themes: light, dark\n"
    "RALPH-FACT: states: default, empty, loading, error, overflow\n"
)
_DEVELOPMENT_EXPIRED = PipelineState(
    phase="development", dev_timebox_active=True, dev_timebox_started_at_epoch=_STARTED
)
_CYCLE_EXPIRED = PipelineState(
    phase="development", cycle_timebox_active=True, cycle_timebox_started_at_epoch=_STARTED
)
_IN_TIME = PipelineState(
    phase="development", dev_timebox_active=True, dev_timebox_started_at_epoch=_NOW - 60.0
)


@dataclasses.dataclass
class _Observed:
    agents: list[str] = dataclasses.field(default_factory=list)
    captures: int = 0
    roles: list[str] = dataclasses.field(default_factory=list)


@pytest.fixture
def observed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Observed:
    seen = _Observed()
    policy = tmp_path / DESIGN_SYSTEM_POLICY_RELPATH
    policy.parent.mkdir(parents=True)
    policy.write_text(_DESIGN_POLICY, encoding="utf-8")
    monkeypatch.setenv("RALPH_BROKER_SECRET", "secret")

    def choose(state: PipelineState, *_a: object, **_k: object) -> InvokeAgentEffect:
        return InvokeAgentEffect(
            agent_name="agent", phase=state.phase, prompt_file="prompt.md", drain=state.phase
        )

    def run_agent(effect: InvokeAgentEffect, *_a: object, **_k: object) -> PipelineEvent:
        seen.agents.append(effect.phase)
        return PipelineEvent.AGENT_SUCCESS

    def lifecycle(
        *, invoke_agent: Callable[[], PipelineEvent], **_k: object
    ) -> tuple[PipelineEvent, None, Callable[[], None]]:
        seen.captures += 1
        return invoke_agent(), None, lambda: None

    def record(*, role: str, **_k: object) -> None:
        seen.roles.append(role)

    monkeypatch.setattr(runner, "call_determine_effect_from_policy", choose)
    monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "execute_effect_with_optional_display", run_agent)
    monkeypatch.setattr(runner, "run_visual_capture_lifecycle", lifecycle)
    monkeypatch.setattr(
        runner, "phase_event_after_agent_run", lambda **_k: PipelineEvent.AGENT_SUCCESS
    )
    monkeypatch.setattr(runner, "record_phase_execution", record)
    return seen


def _step(state: PipelineState, root: Path) -> PipelineState:
    context = make_display_context()
    result = runner.run_pipeline_step(
        state=state,
        policy_bundle=load_policy(_DEFAULTS),
        workspace_scope=WorkspaceScope(root),
        config=UnifiedConfig(),
        display=runner.ParallelDisplay(context),
        display_context=context,
        verbosity=Verbosity.QUIET,
        registry=MagicMock(),
        pipeline_subscriber=None,
        pipeline_deps=dataclasses.replace(
            make_test_pipeline_deps(display_context=context),
            monotonic=lambda: 10.0,
            wall_time=lambda: _NOW,
        ),
        _cycle_sample_box=[None],
        _development_sample_box=[None],
    )
    assert isinstance(result, PipelineState)
    return result


@pytest.mark.parametrize(
    ("state", "review"),
    [
        pytest.param(_DEVELOPMENT_EXPIRED, "development_commit_review", id="development"),
        pytest.param(_CYCLE_EXPIRED, "development_final_commit_review", id="cycle"),
    ],
)
def test_a_step_that_starts_with_an_expired_time_box_is_a_commit_review_step(
    observed: _Observed, tmp_path: Path, state: PipelineState, review: str
) -> None:
    after = _step(state, tmp_path)

    assert observed.agents == [review]
    assert observed.captures == 0
    assert observed.roles == ["commit_review"]
    assert [timing.phase for timing in after.phase_timings] == [review]


def test_a_development_step_within_its_time_box_still_takes_pictures(
    observed: _Observed, tmp_path: Path
) -> None:
    after = _step(_IN_TIME, tmp_path)

    assert observed.agents == ["development"]
    assert observed.captures == 1
    assert observed.roles == ["execution"]
    assert [timing.phase for timing in after.phase_timings] == ["development"]
