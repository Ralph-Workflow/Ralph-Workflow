from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline import checkpoint, runner
from ralph.pipeline.effects import InvokeAgentEffect, SaveCheckpointEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.workspace import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

    from ralph.pipeline.effects import Effect

_POLICY = Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults"


def _calls_counted_after_two_steps(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    effect: Effect,
    run_agent: Callable[..., PipelineEvent],
) -> int:
    monkeypatch.setattr(runner, "call_determine_effect_from_policy", lambda *_a, **_k: effect)
    monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "invoke_execute_effect_with_optional_display", run_agent)
    monkeypatch.setattr(checkpoint, "save", lambda *_a, **_k: None)
    context = make_display_context()
    state = PipelineState(phase="development")
    for _ in range(2):
        result = runner.run_pipeline_step(
            state=state.copy_with(phase="development"),
            policy_bundle=load_policy(_POLICY),
            workspace_scope=WorkspaceScope(root),
            config=UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}}),
            display=runner.ParallelDisplay(context),
            display_context=context,
            verbosity=Verbosity.QUIET,
            registry=MagicMock(),
            pipeline_subscriber=None,
            pipeline_deps=make_test_pipeline_deps(display_context=context),
            _cycle_sample_box=[None],
            _development_sample_box=[None],
        )
        assert isinstance(result, PipelineState)
        state = result
    return state.metrics.total_agent_calls


_DEVELOP = InvokeAgentEffect(agent_name="dev", phase="development", prompt_file="dev.md")


def test_every_agent_launch_is_counted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fail(*_args: object, **_kwargs: object) -> PipelineEvent:
        return PipelineEvent.AGENT_FAILURE

    assert _calls_counted_after_two_steps(monkeypatch, tmp_path, _DEVELOP, fail) == 2


def test_an_agent_that_crashes_still_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def crash(*_args: object, **_kwargs: object) -> PipelineEvent:
        raise RuntimeError("agent crashed")

    assert _calls_counted_after_two_steps(monkeypatch, tmp_path, _DEVELOP, crash) == 2


def test_a_step_that_launches_no_agent_is_not_counted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def unused(*_args: object, **_kwargs: object) -> PipelineEvent:
        return PipelineEvent.CHECKPOINT_SAVED

    assert (
        _calls_counted_after_two_steps(monkeypatch, tmp_path, SaveCheckpointEffect(), unused) == 0
    )
