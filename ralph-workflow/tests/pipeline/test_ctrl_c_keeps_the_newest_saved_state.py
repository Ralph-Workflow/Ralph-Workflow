from __future__ import annotations

import asyncio
import io
import os
import signal
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from rich.console import Console

from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.executor.process import ProcessResult
from ralph.mcp.artifacts.file_backend import PathFileBackend
from ralph.pipeline import checkpoint, runner
from ralph.pipeline.effects import (
    ExitFailureEffect,
    FanOutEffect,
    InvokeAgentEffect,
    PreparePromptEffect,
)
from ralph.pipeline.events import PipelineEvent, WorkerCompletedEvent
from ralph.pipeline.parallel import coordinator
from ralph.pipeline.run_loop import (
    LoopContext,
    execute_with_cleanup,
    save_recovered_rebase_checkpoint,
)
from ralph.pipeline.state import PipelineState
from ralph.pipeline.work_units import WorkUnit
from ralph.pipeline.worker_state import WorkerState, WorkerStatus
from ralph.policy.loader import cached_default_policy_bundle
from ralph.prompts.materialize import MissingPlanHandoffError
from ralph.recovery.connectivity import ConnectivityState
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.storage_pressure import GIB, StorageGuard
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Callable

_INTERRUPTED = 130
_AGENT = InvokeAgentEffect(agent_name="dev", phase="development", prompt_file="prompt.md")
_UNIT = WorkUnit(unit_id="one", description="one", allowed_directories=["src"])


class _Online:
    current_state = ConnectivityState.ONLINE


class _InterruptedWhileSyncing(PathFileBackend):
    def sync_directory(self, path: Path) -> None:
        del path
        raise KeyboardInterrupt


class _Run:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.monkeypatch = monkeypatch
        console = Console(file=io.StringIO(), force_terminal=False, width=200, color_system=None)
        self.context = make_display_context(console=console, env={})
        self.interrupted_while_waiting = False
        self.storage_guard: StorageGuard | None = None
        self.loop_ctx: LoopContext | None = None
        self.save_entry = checkpoint.save

    def _sleep(self, _seconds: float) -> None:
        if self.interrupted_while_waiting:
            raise KeyboardInterrupt

    def start(self, state: PipelineState) -> PipelineState:
        self.loop_ctx = LoopContext(
            policy_bundle=cached_default_policy_bundle(),
            workspace_scope=WorkspaceScope(root=self.root),
            config=UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}}),
            active_display=ParallelDisplay(self.context, workspace_root=self.root),
            display_context=self.context,
            effective_verbosity=Verbosity.QUIET,
            registry=MagicMock(),
            effective_pipeline_subscriber=None,
            controller=RecoveryController(
                options=RecoveryControllerOptions(cycle_cap=10, clock=FakeClock(start=0.0))
            ),
            config_path=None,
            cli_overrides={},
            monitor_stop=None,
            connectivity_monitor=_Online(),
            sleep=self._sleep,
            is_quiet=True,
            snapshot_registry=None,
            pipeline_deps=make_test_pipeline_deps(display_context=self.context),
            process_teardown=lambda: None,
            storage_guard=self.storage_guard,
        )
        self.save_entry(state, checkpoint.run_state_path(self.root))
        exit_code = execute_with_cleanup(
            state, self.loop_ctx, str(state.phase), lambda: None, lambda: None, lambda: None
        )
        assert exit_code == _INTERRUPTED
        resumed = checkpoint.load_for_resume(self.root)
        assert resumed is not None and resumed.interrupted_by_user
        return resumed

    def interrupt_after_saving(self, wanted: Callable[[PipelineState], bool]) -> list[str]:
        really_save = checkpoint.save
        reached: list[str] = []

        def save(state: PipelineState, path: Path = checkpoint.CHECKPOINT_PATH) -> None:
            really_save(state, path)
            if not reached and wanted(state):
                reached.append(str(state.phase))
                raise KeyboardInterrupt

        self.monkeypatch.setattr(checkpoint, "save", save)
        return reached


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Run:
    monkeypatch.setattr(runner, "handle_keyboard_interrupt", lambda _stop: None)
    return _Run(tmp_path, monkeypatch)


def _agent_step(run: _Run, agent: Callable[..., object], next_phase: str) -> None:
    def reduce(
        state: PipelineState, *_args: object, **_kwargs: object
    ) -> tuple[PipelineState, list[object]]:
        return state.copy_with(phase=next_phase), []

    patches: dict[str, Callable[..., object]] = {
        "call_determine_effect_from_policy": lambda *_args, **_kwargs: _AGENT,
        "materialize_agent_prompt_if_needed": lambda *_args, **_kwargs: None,
        "execute_effect_with_optional_display": agent,
        "phase_event_after_agent_run": lambda **_kwargs: PipelineEvent.AGENT_SUCCESS,
        "reducer_reduce": reduce,
    }
    for name, stand_in in patches.items():
        run.monkeypatch.setattr(runner, name, stand_in)


def _effect(run: _Run, effect: object) -> None:
    run.monkeypatch.setattr(
        runner, "call_determine_effect_from_policy", lambda *_args, **_kwargs: effect
    )


def test_after_an_agent_step(run: _Run) -> None:
    _agent_step(run, lambda *_args, **_kwargs: PipelineEvent.AGENT_SUCCESS, "development_analysis")
    reached = run.interrupt_after_saving(lambda state: state.phase == "development_analysis")

    resumed = run.start(PipelineState(phase="development"))

    assert reached == [resumed.phase] == ["development_analysis"]


def test_after_a_step_that_crashed(run: _Run) -> None:
    def crash(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("transport died")

    _agent_step(run, crash, "failed_terminal")
    run.monkeypatch.setattr(runner.logger, "exception", lambda *_args, **_kwargs: None)
    reached = run.interrupt_after_saving(lambda state: state.last_error is not None)

    resumed = run.start(PipelineState(phase="development"))

    assert reached == [resumed.phase]
    assert "transport died" in str(resumed.last_error)


def test_after_a_step_that_only_prepares_the_next_phase(run: _Run) -> None:
    _effect(run, PreparePromptEffect(phase="development", skip_materialization=True))
    reached = run.interrupt_after_saving(lambda state: state.phase == "development")

    resumed = run.start(PipelineState(phase="planning_commit"))

    assert reached == [resumed.phase] == ["development"]


def test_after_a_failure_is_routed_to_recovery(run: _Run) -> None:
    _effect(run, ExitFailureEffect(reason="the agent chain is exhausted"))
    reached = run.interrupt_after_saving(lambda state: state.phase != "development")

    resumed = run.start(PipelineState(phase="development"))

    assert reached == [resumed.phase]
    assert resumed.last_error == "the agent chain is exhausted"


def test_after_parallel_workers_are_done(run: _Run) -> None:
    _effect(run, FanOutEffect(work_units=(_UNIT,), max_workers=1, phase="development"))
    reached = run.interrupt_after_saving(lambda state: state.phase != "development")

    resumed = run.start(
        PipelineState(
            phase="development",
            work_units=(_UNIT,),
            worker_states={"one": WorkerState(unit_id="one", status=WorkerStatus.SUCCEEDED)},
        )
    )

    assert reached == [resumed.phase]


@pytest.mark.parametrize("verified", [False, True])
def test_after_workers_ran_and_after_their_check(run: _Run, verified: bool) -> None:
    async def workers(**_kwargs: object) -> list[object]:
        return [
            PipelineEvent.FAN_OUT_STARTED,
            WorkerCompletedEvent(unit_id="one", exit_code=0),
            PipelineEvent.ALL_WORKERS_COMPLETE,
        ]

    async def check(*_args: object, **_kwargs: object) -> ProcessResult:
        return ProcessResult(("make",), 0, "", "")

    run.monkeypatch.setattr(coordinator, "run_fan_out", workers)
    run.monkeypatch.setattr(runner, "run_process_async", check)
    _effect(
        run,
        FanOutEffect(
            work_units=(_UNIT,),
            max_workers=1,
            phase="development",
            run_post_fanout_verification=verified,
        ),
    )
    _declare_a_check(run.root)
    reached = run.interrupt_after_saving(lambda state: state.phase != "development")

    resumed = run.start(PipelineState(phase="development", work_units=(_UNIT,)))

    assert reached == [resumed.phase]
    assert resumed.phase != "development"


def _declare_a_check(root: Path) -> None:
    policy = root / "docs/ralph-workflow-policy/verification-policy.md"
    policy.parent.mkdir(parents=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `make check-all`\n", "utf-8")


async def _ctrl_c() -> None:
    os.kill(os.getpid(), signal.SIGINT)
    await asyncio.Event().wait()


@pytest.mark.parametrize("pressed_during", ["workers", "check"])
def test_ctrl_c_during_parallel_workers_or_their_check(run: _Run, pressed_during: str) -> None:
    steps: list[str] = []

    async def step(name: str) -> None:
        steps.append(name)
        if name == pressed_during and steps.count(name) == 1:
            await _ctrl_c()

    async def workers(**_kwargs: object) -> list[object]:
        await step("workers")
        return [
            PipelineEvent.FAN_OUT_STARTED,
            WorkerCompletedEvent(unit_id="one", exit_code=0),
            PipelineEvent.ALL_WORKERS_COMPLETE,
        ]

    async def check(*_args: object, **_kwargs: object) -> ProcessResult:
        await step("check")
        return ProcessResult(("sh",), 0, "", "")

    _declare_a_check(run.root)
    run.monkeypatch.setattr(coordinator, "run_fan_out", workers)
    run.monkeypatch.setattr(runner, "run_process_async", check)
    _effect(
        run,
        FanOutEffect(
            work_units=(_UNIT,),
            max_workers=1,
            phase="development",
            run_post_fanout_verification=True,
        ),
    )

    resumed = run.start(PipelineState(phase="development", work_units=(_UNIT,)))

    assert resumed.phase == "development"
    run.interrupt_after_saving(lambda state: state.phase != "development")
    assert run.start(resumed).phase != "development"
    again = ["workers", "check"] if pressed_during == "workers" else ["check"]
    assert steps == ["workers", "check"][: 1 + (pressed_during == "check")] + again


@pytest.mark.parametrize("stopped_by", ["ctrl-c", "a crash", "sigterm"])
def test_stopped_while_the_work_of_the_workers_lands(run: _Run, stopped_by: str) -> None:
    landings: list[str] = []
    finished: list[str] = []
    landing_fails = stopped_by == "a crash"

    def land(**kwargs: object) -> object:
        state = kwargs["state"]
        assert isinstance(state, PipelineState)
        landings.append(str(state.phase))
        if landing_fails:
            raise OSError("the landing broke")
        if stopped_by == "sigterm":
            assert callable(signal.getsignal(signal.SIGTERM))
            os.kill(os.getpid(), signal.SIGTERM)
        else:
            os.kill(os.getpid(), signal.SIGINT)
        finished.append("landing")
        return state

    async def workers(**_kwargs: object) -> list[object]:
        return [
            PipelineEvent.FAN_OUT_STARTED,
            WorkerCompletedEvent(unit_id="one", exit_code=0),
            PipelineEvent.ALL_WORKERS_COMPLETE,
        ]

    run.monkeypatch.setattr(coordinator, "run_fan_out", workers)
    run.monkeypatch.setattr(runner, "_integrate_after_fan_out", land)
    _effect(run, FanOutEffect(work_units=(_UNIT,), max_workers=1, phase="development"))
    if landing_fails:
        run.interrupt_after_saving(lambda state: state.last_error is not None)

    resumed = run.start(PipelineState(phase="development", work_units=(_UNIT,)))

    assert landings != ["development"] and len(landings) == 1
    assert ("the landing broke" in str(resumed.last_error)) is landing_fails
    assert resumed.work_units == ()
    assert finished == (["landing"] if stopped_by == "sigterm" else [])
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


def test_after_a_missing_plan_sends_the_run_back(run: _Run) -> None:
    def no_plan(*_args: object, **_kwargs: object) -> None:
        raise MissingPlanHandoffError("the plan is missing")

    _effect(run, _AGENT)
    run.monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", no_plan)
    reached = run.interrupt_after_saving(lambda state: state.last_error is not None)

    resumed = run.start(PipelineState(phase="development"))

    assert reached == [resumed.phase] == ["planning"]
    assert resumed.last_error == "the plan is missing"


def test_a_rollback_note_does_not_hide_the_state_saved_before_it(run: _Run) -> None:
    def step(**kwargs: object) -> PipelineState:
        del kwargs
        later = PipelineState(
            phase="development_analysis",
            rollback_pending=True,
            rollback_ref="0" * 40,
            rejected_work_kept=True,
        )
        checkpoint.save(later, checkpoint.run_state_path(run.root))
        runner.execute_pending_rollback(later, run.root, cached_default_policy_bundle().pipeline)
        assert checkpoint.rollback_marker_path(run.root).exists()
        raise KeyboardInterrupt

    run.monkeypatch.setattr(runner, "run_pipeline_step", step)

    assert run.start(PipelineState(phase="development")).phase == "development_analysis"


def test_while_the_save_itself_is_still_finishing(run: _Run) -> None:
    def step(**kwargs: object) -> PipelineState:
        del kwargs
        later = PipelineState(phase="development_analysis")
        path = checkpoint.run_state_path(run.root)
        checkpoint.save(later, path, backend=_InterruptedWhileSyncing())
        raise AssertionError("the save was not interrupted")

    run.monkeypatch.setattr(runner, "run_pipeline_step", step)

    assert run.start(PipelineState(phase="development")).phase == "development_analysis"


def test_a_failure_discarded_for_low_disk_space_is_not_kept(run: _Run) -> None:
    free = [50 * GIB]

    def step(**kwargs: object) -> PipelineState:
        del kwargs
        failed = PipelineState(phase=cached_default_policy_bundle().pipeline.recovery.failed_route)
        checkpoint.save(failed, checkpoint.run_state_path(run.root))
        free[0] = 0
        return failed

    def interrupted(_seconds: float) -> None:
        raise KeyboardInterrupt

    run.monkeypatch.setattr(runner, "run_pipeline_step", step)
    run.storage_guard = StorageGuard(
        (run.root,),
        disk_free=lambda _path: free[0],
        volume_of=lambda _path: "one",
        wait=interrupted,
        clock=FakeClock(start=0.0),
    )

    assert run.start(PipelineState(phase="development")).phase == "development"


def test_planning_saved_right_after_a_commit_is_done_once(run: _Run) -> None:
    done: list[str] = []

    def step(**kwargs: object) -> PipelineState:
        state = kwargs["state"]
        assert isinstance(state, PipelineState)
        done.append(str(state.phase))
        if len(done) > 1:
            raise KeyboardInterrupt
        return state.copy_with(phase="planning_analysis")

    run.monkeypatch.setattr(runner, "run_pipeline_step", step)

    resumed = run.start(PipelineState(phase="planning", integration_commit_resume_phase="planning"))

    assert done == ["planning", "planning_analysis"]
    assert resumed.integration_commit_resume_phase is None


def test_while_waiting_after_a_step(run: _Run) -> None:
    def step(**kwargs: object) -> PipelineState:
        del kwargs
        return PipelineState(phase="development_analysis", last_retry_delay_ms=5000)

    run.monkeypatch.setattr(runner, "run_pipeline_step", step)
    run.interrupted_while_waiting = True

    assert run.start(PipelineState(phase="development")).phase == "development_analysis"


def test_after_the_loop_itself_saved_a_later_state(run: _Run) -> None:
    def step(**kwargs: object) -> PipelineState:
        del kwargs
        assert run.loop_ctx is not None
        later = PipelineState(phase="development", last_error="integration put off")
        save_recovered_rebase_checkpoint(later, run.loop_ctx)
        raise KeyboardInterrupt

    run.monkeypatch.setattr(runner, "run_pipeline_step", step)

    resumed = run.start(PipelineState(phase="planning"))

    assert (resumed.phase, resumed.last_error) == ("development", "integration put off")


@pytest.mark.parametrize("own_save_first", [True, False])
def test_what_others_write_into_the_file_is_not_taken_over(run: _Run, own_save_first: bool) -> None:
    path = checkpoint.run_state_path(run.root)
    start = PipelineState(phase="development")

    def step(**kwargs: object) -> PipelineState:
        del kwargs
        if own_save_first:
            checkpoint.save(start.copy_with(phase="development_analysis"), path)
        path.write_text(start.copy_with(phase="planning").model_dump_json(), encoding="utf-8")
        raise KeyboardInterrupt

    run.monkeypatch.setattr(runner, "run_pipeline_step", step)

    expected = "development_analysis" if own_save_first else "development"
    assert run.start(start).phase == expected


@pytest.mark.parametrize("left", [None, "not a saved state"])
def test_a_lost_or_damaged_file_loses_nothing_the_step_saved(run: _Run, left: str | None) -> None:
    def step(**kwargs: object) -> PipelineState:
        del kwargs
        path = checkpoint.run_state_path(run.root)
        checkpoint.save(PipelineState(phase="development_analysis"), path)
        path.unlink()
        if left is not None:
            path.write_text(left, encoding="utf-8")
        raise KeyboardInterrupt

    run.monkeypatch.setattr(runner, "run_pipeline_step", step)

    assert run.start(PipelineState(phase="development")).phase == "development_analysis"


def test_a_save_that_failed_is_not_taken_for_saved(
    run: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    def step(**kwargs: object) -> PipelineState:
        del kwargs
        with monkeypatch.context() as full:
            full.setattr(
                checkpoint, "atomic_write_text_if_changed", MagicMock(side_effect=OSError("full"))
            )
            with pytest.raises(OSError, match="full"):
                checkpoint.save(
                    PipelineState(phase="planning"), checkpoint.run_state_path(run.root)
                )
        raise KeyboardInterrupt

    run.monkeypatch.setattr(runner, "run_pipeline_step", step)

    assert run.start(PipelineState(phase="development")).phase == "development"


def test_a_state_the_step_never_saved_is_kept(run: _Run) -> None:
    def step(**kwargs: object) -> PipelineState:
        del kwargs
        raise KeyboardInterrupt

    run.monkeypatch.setattr(runner, "run_pipeline_step", step)

    resumed = run.start(PipelineState(phase="development", cycle_timebox_consumed_seconds=77.0))

    assert (resumed.phase, resumed.cycle_timebox_consumed_seconds) == ("development", 77.0)
