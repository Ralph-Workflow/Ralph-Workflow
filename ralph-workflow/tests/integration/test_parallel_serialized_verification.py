from __future__ import annotations

import time
from collections import deque
from dataclasses import replace
from io import StringIO
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from rich.console import Console

from ralph.display.context import make_display_context
from ralph.executor.process import ProcessResult
from ralph.pipeline import runner as runner_module
from ralph.pipeline.effects import FanOutEffect
from ralph.pipeline.events import PipelineEvent, WorkerCompletedEvent, WorkerFailedEvent
from ralph.pipeline.publication_gate_slots import GATE_SLOT_WAIT_SECONDS
from ralph.pipeline.state import AgentChainState, PipelineState
from ralph.pipeline.work_units import WorkUnit
from ralph.policy.loader import cached_default_policy_bundle
from ralph.policy.models import (
    AgentChainConfig,
    AgentDrainConfig,
    AgentsPolicy,
    PhaseParallelization,
)
from ralph.prompts.commit_evidence import build_commit_evidence_bundle
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from pathlib import Path


_MAX_AGENT_RETRIES = 3


def _legacy_display() -> runner_module.ParallelDisplay:
    return runner_module.ParallelDisplay(make_display_context())


def _make_work_unit(unit_id: str) -> WorkUnit:
    return WorkUnit(
        unit_id=unit_id,
        description=f"Work unit {unit_id}",
        allowed_directories=[f"src/{unit_id}"],
    )


def _make_policy_bundle(max_workers: int = 2) -> MagicMock:
    bundle = MagicMock()
    para = PhaseParallelization(max_parallel_workers=max_workers, post_fanout_verification=True)
    dev_phase = MagicMock(requires_commit=False, drain="development", role="execution")
    dev_phase.parallelization = para
    bundle.pipeline.phases = {"development": dev_phase}
    bundle.pipeline.recovery.failed_route = "failed_terminal"
    bundle.agents = AgentsPolicy(
        agent_chains={"developer": AgentChainConfig(agents=["developer"])},
        agent_drains={
            "development": AgentDrainConfig(chain="developer", drain_class="development")
        },
    )
    return bundle


@pytest.fixture(autouse=True)
def _declared_check(tmp_path: Path) -> None:
    policy = tmp_path / "docs/ralph-workflow-policy/verification-policy.md"
    policy.parent.mkdir(parents=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `make check-all`\n", "utf-8")


class TestSerializedPostFanoutVerification:
    def test_verification_runs_once_after_workers_succeed(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        unit = _make_work_unit("unit-a")
        effect = FanOutEffect(
            work_units=(unit,),
            max_workers=1,
            run_post_fanout_verification=True,
        )
        state = PipelineState(phase="development", work_units=(unit,))
        policy_bundle = _make_policy_bundle(max_workers=1)
        workspace_scope = WorkspaceScope(tmp_path)

        call_order: list[str] = []

        class _FakeExecutor:
            def __init__(self, command: object, signal_bridge: object | None = None) -> None:
                del command, signal_bridge

        class _FakeMcpFactory:
            def __init__(self, workspace: object) -> None:
                del workspace

        async def _fake_run_fan_out(**kwargs: object) -> list[object]:
            del kwargs
            call_order.append("fan_out")
            return []

        async def _fake_run_process_async(
            command: str,
            args: tuple[object, ...] = (),
            **kwargs: object,
        ) -> ProcessResult:
            del args, kwargs
            call_order.append(f"verify:{command}")
            return ProcessResult(
                command=(command,),
                returncode=0,
                stdout="All checks passed!",
                stderr="",
            )

        monkeypatch.setattr(
            "ralph.interrupt.asyncio_bridge.install_signal_handlers", lambda *args: None
        )
        monkeypatch.setattr(
            "ralph.agents.subprocess_executor.SubprocessAgentExecutor",
            _FakeExecutor,
        )
        monkeypatch.setattr(
            "ralph.mcp.server.factory_impl.DynamicBindingMcpServerFactory", _FakeMcpFactory
        )
        monkeypatch.setattr("ralph.pipeline.parallel.coordinator.run_fan_out", _fake_run_fan_out)
        monkeypatch.setattr("ralph.pipeline.runner.run_process_async", _fake_run_process_async)
        monkeypatch.setattr(runner_module.ckpt, "save", lambda _state, *_args, **_kwargs: None)

        runner_module.execute_fan_out_sync(
            effect=effect,
            state=state,
            display=_legacy_display(),
            policy_bundle=policy_bundle,
            workspace_scope=workspace_scope,
        )

        assert "fan_out" in call_order
        verify_calls = [c for c in call_order if c.startswith("verify:")]
        assert len(verify_calls) == 1, f"Expected exactly 1 verification call, got: {call_order}"

    def test_verification_runs_after_fan_out_not_before(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        unit = _make_work_unit("unit-a")
        effect = FanOutEffect(
            work_units=(unit,),
            max_workers=1,
            run_post_fanout_verification=True,
        )
        state = PipelineState(phase="development", work_units=(unit,))
        policy_bundle = _make_policy_bundle(max_workers=1)
        workspace_scope = WorkspaceScope(tmp_path)

        call_order: list[str] = []

        class _FakeExecutor:
            def __init__(self, command: object, signal_bridge: object | None = None) -> None:
                del command, signal_bridge

        class _FakeMcpFactory:
            def __init__(self, workspace: object) -> None:
                del workspace

        async def _fake_run_fan_out(**kwargs: object) -> list[object]:
            del kwargs
            call_order.append("fan_out")
            return []

        async def _fake_run_process_async(
            command: str,
            args: tuple[object, ...] = (),
            **kwargs: object,
        ) -> ProcessResult:
            del args, kwargs
            call_order.append("verify")
            return ProcessResult(command=(command,), returncode=0, stdout="", stderr="")

        monkeypatch.setattr(
            "ralph.interrupt.asyncio_bridge.install_signal_handlers", lambda *args: None
        )
        monkeypatch.setattr(
            "ralph.agents.subprocess_executor.SubprocessAgentExecutor",
            _FakeExecutor,
        )
        monkeypatch.setattr(
            "ralph.mcp.server.factory_impl.DynamicBindingMcpServerFactory", _FakeMcpFactory
        )
        monkeypatch.setattr("ralph.pipeline.parallel.coordinator.run_fan_out", _fake_run_fan_out)
        monkeypatch.setattr("ralph.pipeline.runner.run_process_async", _fake_run_process_async)
        monkeypatch.setattr(runner_module.ckpt, "save", lambda _state, *_args, **_kwargs: None)

        runner_module.execute_fan_out_sync(
            effect=effect,
            state=state,
            display=_legacy_display(),
            policy_bundle=policy_bundle,
            workspace_scope=workspace_scope,
        )

        assert call_order == ["fan_out", "verify"], (
            f"fan_out must complete before verify with no extra work, got: {call_order}"
        )

    def test_verification_skipped_when_run_post_fanout_verification_false(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        unit = _make_work_unit("unit-a")
        effect = FanOutEffect(
            work_units=(unit,),
            max_workers=1,
            run_post_fanout_verification=False,
        )
        state = PipelineState(phase="development", work_units=(unit,))
        policy_bundle = _make_policy_bundle(max_workers=1)
        workspace_scope = WorkspaceScope(tmp_path)
        verify_calls: list[str] = []

        class _FakeExecutor:
            def __init__(self, command: object, signal_bridge: object | None = None) -> None:
                del command, signal_bridge

        class _FakeMcpFactory:
            def __init__(self, workspace: object) -> None:
                del workspace

        async def _fake_run_fan_out(**kwargs: object) -> list[object]:
            del kwargs
            return []

        async def _fake_run_process_async(
            command: str,
            args: tuple[object, ...] = (),
            **kwargs: object,
        ) -> ProcessResult:
            del args, kwargs
            verify_calls.append(command)
            return ProcessResult(command=(command,), returncode=0, stdout="", stderr="")

        monkeypatch.setattr(
            "ralph.interrupt.asyncio_bridge.install_signal_handlers", lambda *args: None
        )
        monkeypatch.setattr(
            "ralph.agents.subprocess_executor.SubprocessAgentExecutor",
            _FakeExecutor,
        )
        monkeypatch.setattr(
            "ralph.mcp.server.factory_impl.DynamicBindingMcpServerFactory", _FakeMcpFactory
        )
        monkeypatch.setattr("ralph.pipeline.parallel.coordinator.run_fan_out", _fake_run_fan_out)
        monkeypatch.setattr("ralph.pipeline.runner.run_process_async", _fake_run_process_async)
        monkeypatch.setattr(runner_module.ckpt, "save", lambda _state, *_args, **_kwargs: None)

        runner_module.execute_fan_out_sync(
            effect=effect,
            state=state,
            display=_legacy_display(),
            policy_bundle=policy_bundle,
            workspace_scope=workspace_scope,
        )

        assert verify_calls == [], (
            f"Verification should not run when flag is False, got: {verify_calls}"
        )

    def test_determine_effect_enables_post_fanout_verification(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        unit_a = _make_work_unit("unit-a")
        unit_b = _make_work_unit("unit-b")
        state = PipelineState(phase="development", work_units=(unit_a, unit_b))
        policy_bundle = _make_policy_bundle(max_workers=2)

        effect = runner_module.determine_effect_from_policy(state, policy_bundle)

        assert isinstance(effect, FanOutEffect)
        assert effect.run_post_fanout_verification is True, (
            "_determine_effect_from_policy must enable run_post_fanout_verification "
            "for same-workspace parallel execution"
        )

    def test_verification_skipped_when_any_worker_fails(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:

        unit = _make_work_unit("unit-a")
        effect = FanOutEffect(
            work_units=(unit,),
            max_workers=1,
            run_post_fanout_verification=True,
        )
        state = PipelineState(phase="development", work_units=(unit,))
        policy_bundle = _make_policy_bundle(max_workers=1)
        workspace_scope = WorkspaceScope(tmp_path)
        verify_calls: list[str] = []

        class _FakeExecutor:
            def __init__(self, command: object, signal_bridge: object | None = None) -> None:
                del command, signal_bridge

        class _FakeMcpFactory:
            def __init__(self, workspace: object) -> None:
                del workspace

        async def _fake_run_fan_out_with_failure(**kwargs: object) -> list[WorkerFailedEvent]:
            del kwargs
            return [WorkerFailedEvent(unit_id="unit-a", exit_code=1, error="worker crashed")]

        async def _fake_run_process_async(
            command: str,
            args: tuple[object, ...] = (),
            **kwargs: object,
        ) -> ProcessResult:
            del args, kwargs
            verify_calls.append(command)
            return ProcessResult(command=(command,), returncode=0, stdout="", stderr="")

        monkeypatch.setattr(
            "ralph.interrupt.asyncio_bridge.install_signal_handlers", lambda *args: None
        )
        monkeypatch.setattr(
            "ralph.agents.subprocess_executor.SubprocessAgentExecutor",
            _FakeExecutor,
        )
        monkeypatch.setattr(
            "ralph.mcp.server.factory_impl.DynamicBindingMcpServerFactory", _FakeMcpFactory
        )
        monkeypatch.setattr(
            "ralph.pipeline.parallel.coordinator.run_fan_out", _fake_run_fan_out_with_failure
        )
        monkeypatch.setattr("ralph.pipeline.runner.run_process_async", _fake_run_process_async)
        monkeypatch.setattr(runner_module.ckpt, "save", lambda _state, *_args, **_kwargs: None)

        runner_module.execute_fan_out_sync(
            effect=effect,
            state=state,
            display=_legacy_display(),
            policy_bundle=policy_bundle,
            workspace_scope=workspace_scope,
        )

        assert verify_calls == [], (
            f"Verification must not run when a worker failed, got: {verify_calls}"
        )

    def test_post_fanout_verification_failure_routes_to_recovery(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        unit = _make_work_unit("unit-a")
        effect = FanOutEffect(
            work_units=(unit,),
            max_workers=1,
            run_post_fanout_verification=True,
        )
        exhausted_chain = AgentChainState(agents=[], current_index=0, retries=_MAX_AGENT_RETRIES)
        state = PipelineState(
            phase="development",
            work_units=(unit,),
            phase_chains={"development": exhausted_chain},
        )
        policy_bundle = _make_policy_bundle(max_workers=1)
        workspace_scope = WorkspaceScope(tmp_path)

        verify_failure_output = "type check failed: 3 errors found"

        class _FakeExecutor:
            def __init__(self, command: object, signal_bridge: object | None = None) -> None:
                del command, signal_bridge

        class _FakeMcpFactory:
            def __init__(self, workspace: object) -> None:
                del workspace

        async def _fake_run_fan_out(**kwargs: object) -> list[object]:
            del kwargs
            return []

        async def _fake_run_process_async(
            command: str,
            args: tuple[object, ...] = (),
            **kwargs: object,
        ) -> ProcessResult:
            del args, kwargs
            return ProcessResult(
                command=(command,),
                returncode=1,
                stdout=verify_failure_output,
                stderr="",
            )

        monkeypatch.setattr(
            "ralph.interrupt.asyncio_bridge.install_signal_handlers", lambda *args: None
        )
        monkeypatch.setattr(
            "ralph.agents.subprocess_executor.SubprocessAgentExecutor",
            _FakeExecutor,
        )
        monkeypatch.setattr(
            "ralph.mcp.server.factory_impl.DynamicBindingMcpServerFactory", _FakeMcpFactory
        )
        monkeypatch.setattr("ralph.pipeline.parallel.coordinator.run_fan_out", _fake_run_fan_out)
        monkeypatch.setattr("ralph.pipeline.runner.run_process_async", _fake_run_process_async)
        monkeypatch.setattr(runner_module.ckpt, "save", lambda _state, *_args, **_kwargs: None)

        final_state = runner_module.execute_fan_out_sync(
            effect=effect,
            state=state,
            display=_legacy_display(),
            policy_bundle=policy_bundle,
            workspace_scope=workspace_scope,
        )

        assert final_state.phase == "failed_terminal", (
            f"Expected 'failed_terminal' after verification failure, got: {final_state.phase}"
        )
        assert final_state.last_error is not None, (
            "last_error must be set after verification failure"
        )
        assert verify_failure_output in (final_state.last_error or ""), (
            f"last_error must contain the verification output, got: {final_state.last_error!r}"
        )

    def test_verification_runs_after_all_workers_finish_never_concurrently(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:

        units = tuple(
            WorkUnit(
                unit_id=f"unit-{number}",
                description=f"Work unit {number}",
                allowed_directories=[f"src/unit-{number}"],
                step_ids=[f"S-{number}"],
            )
            for number in range(1, 6)
        )
        effect = FanOutEffect(
            work_units=units,
            max_workers=5,
            run_post_fanout_verification=True,
        )
        state = PipelineState(phase="development", work_units=units)
        policy_bundle = _make_policy_bundle(max_workers=5)
        workspace_scope = WorkspaceScope(tmp_path)

        timestamps: dict[str, float] = {}
        call_order: list[str] = []

        class _FakeExecutor:
            def __init__(self, command: object, signal_bridge: object | None = None) -> None:
                del command, signal_bridge

        class _FakeMcpFactory:
            def __init__(self, workspace: object) -> None:
                del workspace

        async def _fake_run_fan_out(**kwargs: object) -> list[object]:
            del kwargs
            timestamps["fan_out_started"] = time.monotonic()
            call_order.append("fan_out")
            call_order.extend(f"worker:{unit.unit_id}" for unit in units)
            timestamps["fan_out_ended"] = time.monotonic()
            return [WorkerCompletedEvent(unit_id=unit.unit_id, exit_code=0) for unit in units]

        async def _fake_run_process_async(
            command: str,
            args: tuple[object, ...] = (),
            **kwargs: object,
        ) -> ProcessResult:
            del args, kwargs
            timestamps["verify_started"] = time.monotonic()
            call_order.append("verify")
            timestamps["verify_ended"] = time.monotonic()
            return ProcessResult(command=(command,), returncode=0, stdout="OK", stderr="")

        monkeypatch.setattr(
            "ralph.interrupt.asyncio_bridge.install_signal_handlers", lambda *args: None
        )
        monkeypatch.setattr(
            "ralph.agents.subprocess_executor.SubprocessAgentExecutor",
            _FakeExecutor,
        )
        monkeypatch.setattr(
            "ralph.mcp.server.factory_impl.DynamicBindingMcpServerFactory", _FakeMcpFactory
        )
        monkeypatch.setattr("ralph.pipeline.parallel.coordinator.run_fan_out", _fake_run_fan_out)
        monkeypatch.setattr("ralph.pipeline.runner.run_process_async", _fake_run_process_async)
        monkeypatch.setattr(runner_module.ckpt, "save", lambda _state, *_args, **_kwargs: None)

        runner_module.execute_fan_out_sync(
            effect=effect,
            state=state,
            display=_legacy_display(),
            policy_bundle=policy_bundle,
            workspace_scope=workspace_scope,
        )

        assert "fan_out" in call_order, "fan_out must have been called"
        assert "verify" in call_order, "verify must have been called"
        assert call_order.index("fan_out") < call_order.index("verify"), (
            f"fan_out must precede verify, got: {call_order}"
        )
        assert call_order[-1] == "verify"
        assert [entry for entry in call_order if entry.startswith("worker:")] == [
            f"worker:{unit.unit_id}" for unit in units
        ]
        assert timestamps["verify_started"] >= timestamps["fan_out_ended"], (
            f"verify must not start before fan_out ends: "
            f"fan_out_ended={timestamps['fan_out_ended']}, "
            f"verify_started={timestamps['verify_started']}"
        )
        verify_calls = [c for c in call_order if c == "verify"]
        assert len(verify_calls) == 1, (
            f"verify must run exactly once, got {len(verify_calls)} calls: {call_order}"
        )


_ALLOWED: deque[float] = deque(maxlen=1)


def _finished_wave(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    exit_code: int = 0,
    *,
    minutes: float = 0,
    printed: str = "3 errors found",
) -> tuple[list[tuple[object, ...]], list[str], PipelineState, str]:
    checks: list[tuple[object, ...]] = []
    landed: list[str] = []
    now = [0.0]
    unit = _make_work_unit("unit-a")
    output = StringIO()
    console = Console(file=output, force_terminal=False, width=300, color_system=None)
    context = make_display_context(console=console, env={})

    async def workers(**_kwargs: object) -> list[object]:
        return [
            PipelineEvent.FAN_OUT_STARTED,
            WorkerCompletedEvent(unit_id="unit-a", exit_code=0),
            PipelineEvent.ALL_WORKERS_COMPLETE,
        ]

    async def check(command: str, args: tuple[str, ...], **kwargs: object) -> ProcessResult:
        del command
        checks.append((*args[-3:], kwargs.get("cwd")))
        _ALLOWED.append(float(str(kwargs.get("timeout"))))
        now[0] += minutes * 60
        return ProcessResult(("sh",), exit_code, printed, "no slot became free")

    def land(state: PipelineState) -> PipelineState:
        landed.append(str(state.phase))
        return state

    monkeypatch.setattr("ralph.pipeline.parallel.coordinator.run_fan_out", workers)
    state = runner_module.execute_fan_out_sync(
        effect=FanOutEffect(work_units=(unit,), max_workers=1, run_post_fanout_verification=True),
        state=PipelineState(phase="development", work_units=(unit,)),
        display=runner_module.ParallelDisplay(context),
        pipeline_deps=replace(make_test_pipeline_deps(context), monotonic=lambda: now[0]),
        policy_bundle=cached_default_policy_bundle(),
        workspace_scope=WorkspaceScope(root),
        _run_process_async=check,
        _on_successful_completion=land,
    )
    return checks, landed, state, output.getvalue()


def test_the_check_is_the_command_the_project_declares(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    checks, landed, state, _ = _finished_wave(monkeypatch, tmp_path)

    assert checks == [("sh", "-c", "exec 2>&1\nmake check-all", tmp_path)]
    assert landed == [state.phase] != ["development"]


@pytest.mark.parametrize(
    ("policy", "said"),
    [
        (None, "declares no authoritative_verify_command"),
        ("RALPH-FACT: authoritative_verify_command: run 'all of it\n", "declares no runnable"),
    ],
)
def test_without_a_command_to_run_the_check_is_skipped_and_said_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, policy: str | None, said: str
) -> None:
    declared = tmp_path / "docs/ralph-workflow-policy/verification-policy.md"
    declared.unlink()
    if policy is not None:
        declared.write_text(policy, encoding="utf-8")

    checks, landed, state, shown = _finished_wave(monkeypatch, tmp_path)

    assert checks == []
    assert landed == [state.phase] != ["development"]
    assert said in shown


def test_work_that_fails_the_check_does_not_land(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, landed, state, _ = _finished_wave(monkeypatch, tmp_path, exit_code=7)

    assert landed == []
    assert state.phase == "failed_terminal"
    assert "`make check-all` (exit 7): 3 errors found" in str(state.last_error)
    summary = tmp_path / ".agent/artifacts/parallel_development_summary.md"
    assert "failed (exit code 7)" in summary.read_text(encoding="utf-8")


def test_a_failed_check_names_its_cause_and_not_all_of_its_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    steps = "\n".join(f"compiled part {number}" for number in range(20_000))
    output = f"{steps}\nFAILED tests/test_cart.py::test_total\nmake: *** [check-all] Error 1"

    _, _, state, _ = _finished_wave(monkeypatch, tmp_path, exit_code=2, printed=output)

    told = str(state.last_error)
    assert "FAILED tests/test_cart.py::test_total" in told
    assert "no slot became free" not in told
    assert len(told) < len(output) / 10


@pytest.mark.parametrize("output", ["nope", ""])
def test_a_check_that_fails_without_an_error_line_shows_what_there_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, output: str
) -> None:
    _, _, state, _ = _finished_wave(monkeypatch, tmp_path, exit_code=1, printed=output)

    assert str(state.last_error).endswith(f"(exit 1): {output or 'no slot became free'}")


@pytest.mark.parametrize(
    ("declared", "minutes"),
    [
        ("3 hours, enforced by the build script", 180),
        ("5400s", 90),
        ("120 seconds", 30),
        ("RALPH-PENDING (assumed 3 hours)", 30),
        ("whatever it takes", 30),
    ],
)
def test_a_longer_time_that_the_project_declares_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, declared: str, minutes: int
) -> None:
    policy = tmp_path / "docs/ralph-workflow-policy/verification-policy.md"
    with policy.open("a", encoding="utf-8") as facts:
        facts.write(f"RALPH-FACT: verification_enforced_limit: {declared}\n")

    _finished_wave(monkeypatch, tmp_path)

    assert list(_ALLOWED) == [GATE_SLOT_WAIT_SECONDS + minutes * 60]


@pytest.mark.parametrize(
    ("minutes", "said", "outcome"),
    [
        (60, "after 60 minutes and has no result: time ran out", "ran out of time"),
        (7, "failed: `make check-all` (exit 124)", "failed"),
    ],
)
def test_a_check_that_ran_out_of_time_is_not_called_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, minutes: int, said: str, outcome: str
) -> None:
    _, landed, state, _ = _finished_wave(monkeypatch, tmp_path, exit_code=124, minutes=minutes)

    assert landed == []
    assert said in str(state.last_error)
    summary = tmp_path / ".agent/artifacts/parallel_development_summary.md"
    told = summary.read_text(encoding="utf-8")
    assert f"Ran: yes \u2014 {outcome} (exit code 124)" in told
    assert f"workspace verification {outcome}" in told
    evidence = build_commit_evidence_bundle(tmp_path, source=_NothingChanged())
    assert evidence.verification_facts == (
        f"post-fanout workspace verification {outcome} (exit code 124)",
    )


class _NothingChanged:
    def list_changed_paths(self, _repo_root: Path) -> list[str]:
        return []

    def commit_generation_diff(self, _repo_root: Path) -> str:
        return ""
