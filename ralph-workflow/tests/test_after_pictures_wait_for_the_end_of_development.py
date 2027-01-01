from __future__ import annotations

import hashlib
import shutil
from functools import partial
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from loguru import logger

from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.executor.process import ProcessResult, ProcessRunOptions
from ralph.mcp.tools.workspace import handle_media_capture
from ralph.pipeline import checkpoint, runner
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import AgentFailureEvent, PipelineEvent
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle
from ralph.visual.before_set import before_set_notice
from ralph.workspace import FsWorkspace, WorkspaceScope
from tests._capture_project import project_whose_capture_writes_a_folder
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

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


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(lambda message: seen.append(str(message)), level="WARNING")
    yield seen
    logger.remove(sink)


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


def _block_the_ledger(step: _Step) -> Path:
    fingerprint = hashlib.sha256(b"secret").hexdigest()[:32]
    ledger = step.root / f".agent/tmp/mcp-wire-ledger-{fingerprint}.jsonl"
    ledger.unlink(missing_ok=True)
    ledger.mkdir(parents=True)
    return ledger


def _saved_phase(step: _Step) -> str | None:
    saved = checkpoint.load_for_resume(step.root)
    return None if saved is None else saved.phase


def test_a_ledger_that_cannot_be_written_does_not_end_the_run(
    step: _Step, warnings: list[str]
) -> None:
    ledger = _block_the_ledger(step)

    runs = [step.run() for _attempt in range(2)]

    assert runs[0] == [f"{_SET} pictures", "agent", "next step chosen"]
    assert runs[1] == ["agent", f"{_SET} pictures", "next step chosen"]
    (line,) = (line for line in warnings if "ledger" in line)
    assert str(ledger) in line and "Is a directory" in line
    assert "ledger" in before_set_notice(FsWorkspace(step.root))


def test_a_ledger_that_breaks_after_the_last_attempt_keeps_the_chosen_next_step(
    step: _Step, warnings: list[str]
) -> None:
    step.agent_event = _FAILED
    step.run()
    step.next_phase = "development_commit_review"
    ledger = _block_the_ledger(step)

    assert step.run() == ["agent", "next step chosen", f"{_SET} pictures"]
    assert _saved_phase(step) == "development_commit_review"
    assert any(str(ledger) in line for line in warnings)


def test_the_next_step_is_saved_before_the_late_pictures_are_taken(
    step: _Step, monkeypatch: pytest.MonkeyPatch
) -> None:
    step.agent_event = _FAILED
    step.run()
    step.next_phase = "development_commit_review"
    saved: list[str | None] = []

    def render(*args: object, **options: object) -> ProcessResult:
        del args, options
        saved.append(_saved_phase(step))
        return ProcessResult(("capture",), 1, "", "too slow")

    monkeypatch.setattr(
        "ralph.mcp.tools.workspace._media_capture.handle_media_capture",
        partial(handle_media_capture, executor=render),
    )
    step.run()

    assert saved == ["development_commit_review"]


def test_a_run_that_is_over_takes_no_pictures(step: _Step) -> None:
    step.agent_event = _FAILED
    step.run()
    step.next_phase = "failed_terminal"

    assert step.run() == ["agent", "next step chosen"]


def test_a_ledger_error_that_comes_back_is_named_again(step: _Step, warnings: list[str]) -> None:
    ledger = _block_the_ledger(step)
    step.run()
    ledger.rmdir()
    step.run()
    _block_the_ledger(step)
    step.run()

    assert len([line for line in warnings if str(ledger) in line]) == 2
