from __future__ import annotations

import shutil
from functools import partial
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.executor.process import ProcessResult, ProcessRunOptions
from ralph.mcp.tools.workspace import handle_media_capture
from ralph.pipeline import runner
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import AgentFailureEvent, PipelineEvent
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle
from ralph.workspace import WorkspaceScope
from tests._capture_project import project_whose_capture_writes_a_folder
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

_SET = 10
_FAILED = AgentFailureEvent(phase="development", agent="dev", reason="usage limit reached")
_SUCCEEDED = PipelineEvent.AGENT_SUCCESS


class _Step:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.did: list[str] = []
        self.agent_event: object = _SUCCEEDED
        self.judged: object = _SUCCEEDED
        self.next_phase = "development"
        self.capture_fails_after: str | None = None

    def render(
        self, command: str, args: Sequence[str] = (), *, options: ProcessRunOptions | None = None
    ) -> ProcessResult:
        assert options is not None and options.env is not None
        self.did.append("picture")
        if self.capture_fails_after is not None and self.capture_fails_after in self.did:
            return ProcessResult((command, *args), 1, "", "too slow\n")
        shutil.copyfile(self.root / "page.png", options.env["RALPH_CAPTURE_OUTPUT"])
        return ProcessResult((command, *args), 0, "", "")

    def agent(self, *_args: object, **_kwargs: object) -> object:
        self.did.append("agent")
        return self.agent_event

    def reduce(
        self, state: PipelineState, *_args: object, **_kwargs: object
    ) -> tuple[PipelineState, list[object]]:
        self.did.append("next step chosen")
        return state.copy_with(phase=self.next_phase), []

    def run(self) -> list[str]:
        self.did.clear()
        context = make_display_context()
        runner.run_pipeline_step(
            state=PipelineState(phase="development"),
            policy_bundle=cached_default_policy_bundle(),
            workspace_scope=WorkspaceScope(self.root),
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
        return [
            f"{len(list(same))} pictures" if name == "picture" else name
            for name, same in groupby(self.did)
        ]


@pytest.fixture
def step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Step:
    project_whose_capture_writes_a_folder(tmp_path)
    found = _Step(tmp_path)
    monkeypatch.setenv("RALPH_BROKER_SECRET", "secret")

    def effect_of(state: PipelineState, *_args: object, **_kwargs: object) -> InvokeAgentEffect:
        return InvokeAgentEffect(agent_name="dev", phase=state.phase, prompt_file="prompt.md")

    patches: dict[str, Callable[..., object]] = {
        "call_determine_effect_from_policy": effect_of,
        "materialize_agent_prompt_if_needed": lambda *_args, **_kwargs: None,
        "execute_effect_with_optional_display": found.agent,
        "phase_event_after_agent_run": lambda **_kwargs: found.judged,
        "render_phase_failure_report": lambda *_args, **_kwargs: None,
        "reducer_reduce": found.reduce,
    }
    for name, stand_in in patches.items():
        monkeypatch.setattr(runner, name, stand_in)
    monkeypatch.setattr(
        "ralph.mcp.tools.workspace._media_capture.handle_media_capture",
        partial(handle_media_capture, executor=found.render),
    )
    return found


def test_a_failed_attempt_takes_no_after_pictures_while_development_goes_on(step: _Step) -> None:
    step.agent_event = _FAILED

    assert step.run() == [f"{_SET} pictures", "agent", "next step chosen"]
    assert step.run() == ["agent", "next step chosen"]


def test_an_attempt_without_its_result_takes_none_either(step: _Step) -> None:
    step.judged = _FAILED

    assert step.run() == [f"{_SET} pictures", "agent", "next step chosen"]


def test_a_failed_attempt_that_ends_development_takes_them_once(step: _Step) -> None:
    step.agent_event = _FAILED
    step.run()
    step.next_phase = "development_commit_review"

    assert step.run() == ["agent", "next step chosen", f"{_SET} pictures"]


def test_a_declared_result_takes_them_before_the_next_step(step: _Step) -> None:
    step.run()
    step.next_phase = "development_analysis"

    assert step.run() == ["agent", f"{_SET} pictures", "next step chosen"]


def test_a_failed_picture_after_development_stops_nothing(step: _Step) -> None:
    step.agent_event = _FAILED
    step.next_phase = "development_commit_review"
    step.capture_fails_after = "next step chosen"

    assert step.run() == [f"{_SET} pictures", "agent", "next step chosen", "1 pictures"]
