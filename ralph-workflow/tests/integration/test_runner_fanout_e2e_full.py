from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.display.context import make_display_context
from ralph.executor.process import ProcessResult
from ralph.pipeline import runner as runner_module
from ralph.pipeline.effects import FanOutEffect
from ralph.pipeline.events import PipelineEvent, WorkerCompletedEvent, WorkerFailedEvent
from ralph.pipeline.parallel import coordinator
from ralph.pipeline.state import PipelineState
from ralph.pipeline.work_units import WorkUnit
from ralph.policy.models import (
    AgentChainConfig,
    AgentDrainConfig,
    AgentsPolicy,
    PhaseParallelization,
)
from ralph.workspace.scope import WorkspaceScope
from tests.plan_fixtures import development_result_markdown

if TYPE_CHECKING:
    from pathlib import Path


pytestmark = pytest.mark.timeout_seconds(5)


def _legacy_display() -> runner_module.ParallelDisplay:
    return runner_module.ParallelDisplay(make_display_context())


def _make_work_unit(uid: str) -> WorkUnit:
    return WorkUnit(
        unit_id=uid,
        description=f"Work unit {uid}",
        allowed_directories=[f"src/{uid}"],
    )


def _make_policy_bundle(max_workers: int = 2) -> MagicMock:

    bundle = MagicMock()
    para = PhaseParallelization(
        max_parallel_workers=max_workers,
        post_fanout_verification=True,
    )
    dev_phase = MagicMock(requires_commit=False, drain="development")
    dev_phase.parallelization = para
    bundle.pipeline.phases = {"development": dev_phase}
    bundle.agents = AgentsPolicy(
        agent_chains={"developer": AgentChainConfig(agents=["developer"])},
        agent_drains={
            "development": AgentDrainConfig(chain="developer", drain_class="development")
        },
    )
    type(bundle.pipeline).parallel_execution = property(
        lambda self: (_ for _ in ()).throw(
            AttributeError("parallel_execution removed — use phases[phase].parallelization")
        )
    )
    return bundle


def _seed_artifact(repo_root: Path, unit_id: str) -> None:
    artifact_dir = repo_root / ".agent" / "workers" / unit_id / "artifacts"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "development_result.md").write_text(
        development_result_markdown(unit_id),
        encoding="utf-8",
    )


def _patch_infra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "ralph.interrupt.asyncio_bridge.install_signal_handlers", lambda *args: None
    )
    monkeypatch.setattr(
        "ralph.agents.subprocess_executor.SubprocessAgentExecutor",
        type("_Fake", (), {"__init__": lambda s, *a, **k: None}),
    )
    monkeypatch.setattr(
        "ralph.mcp.server.factory_impl.DynamicBindingMcpServerFactory",
        type("_Fake", (), {"__init__": lambda s, *a, **k: None}),
    )


@pytest.fixture(autouse=True)
def _declared_check(tmp_path: Path) -> None:
    policy = tmp_path / "docs/ralph-workflow-policy/verification-policy.md"
    policy.parent.mkdir(parents=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `make check-all`\n", "utf-8")


class TestFanoutVerificationAndHandoff:
    def test_fanout_then_serialized_post_fanout_verification_runs_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _seed_artifact(tmp_path, "unit-a")
        _seed_artifact(tmp_path, "unit-b")

        unit_a = _make_work_unit("unit-a")
        unit_b = _make_work_unit("unit-b")
        effect = FanOutEffect(
            work_units=(unit_a, unit_b),
            max_workers=2,
            run_post_fanout_verification=True,
        )
        state = PipelineState(phase="development", work_units=(unit_a, unit_b))
        workspace_scope = WorkspaceScope(tmp_path)
        policy_bundle = _make_policy_bundle(max_workers=2)

        verify_call_count: list[int] = [0]

        async def _fake_run_fan_out(**kwargs: object) -> list[object]:
            return [
                PipelineEvent.FAN_OUT_STARTED,
                WorkerCompletedEvent(unit_id="unit-a", exit_code=0),
                WorkerCompletedEvent(unit_id="unit-b", exit_code=0),
                PipelineEvent.ALL_WORKERS_COMPLETE,
            ]

        async def _fake_run_process_async(
            command: str, args: object = (), **kwargs: object
        ) -> ProcessResult:
            verify_call_count[0] += 1
            return ProcessResult(command=(command,), returncode=0, stdout="OK", stderr="")

        _patch_infra(monkeypatch)
        monkeypatch.setattr(coordinator, "run_fan_out", _fake_run_fan_out)
        monkeypatch.setattr("ralph.pipeline.runner.run_process_async", _fake_run_process_async)
        monkeypatch.setattr(runner_module.ckpt, "save", lambda _state, *_args, **_kwargs: None)

        runner_module.execute_fan_out_sync(
            effect=effect,
            state=state,
            display=_legacy_display(),
            policy_bundle=policy_bundle,
            workspace_scope=workspace_scope,
        )

        assert verify_call_count[0] == 1, (
            f"Verification must run exactly once, got {verify_call_count[0]} calls"
        )
        handoff_path = tmp_path / ".agent" / "DEVELOPMENT_RESULT.md"
        assert handoff_path.exists(), (
            "DEVELOPMENT_RESULT.md must be written after fan-out completes"
        )
        content = handoff_path.read_text()
        assert "all_succeeded: true" in content
        assert "unit-a" in content
        assert "unit-b" in content

    def test_post_fanout_verification_skipped_when_flag_false(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _seed_artifact(tmp_path, "unit-a")
        _seed_artifact(tmp_path, "unit-b")

        unit_a = _make_work_unit("unit-a")
        unit_b = _make_work_unit("unit-b")
        effect = FanOutEffect(
            work_units=(unit_a, unit_b),
            max_workers=2,
            run_post_fanout_verification=False,
        )
        state = PipelineState(phase="development", work_units=(unit_a, unit_b))
        workspace_scope = WorkspaceScope(tmp_path)
        policy_bundle = _make_policy_bundle(max_workers=2)

        verify_calls: list[str] = []

        async def _fake_run_fan_out(**kwargs: object) -> list[object]:
            return [
                PipelineEvent.FAN_OUT_STARTED,
                WorkerCompletedEvent(unit_id="unit-a", exit_code=0),
                WorkerCompletedEvent(unit_id="unit-b", exit_code=0),
                PipelineEvent.ALL_WORKERS_COMPLETE,
            ]

        async def _fake_run_process_async(
            command: str, args: object = (), **kwargs: object
        ) -> ProcessResult:
            verify_calls.append(command)
            return ProcessResult(command=(command,), returncode=0, stdout="OK", stderr="")

        _patch_infra(monkeypatch)
        monkeypatch.setattr(coordinator, "run_fan_out", _fake_run_fan_out)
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
            f"Verification must not run when flag=False, got calls: {verify_calls}"
        )

    def test_partial_failure_writes_honest_handoff_and_skips_verification(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _seed_artifact(tmp_path, "unit-a")

        unit_a = _make_work_unit("unit-a")
        unit_b = _make_work_unit("unit-b")
        effect = FanOutEffect(
            work_units=(unit_a, unit_b),
            max_workers=2,
            run_post_fanout_verification=True,
        )
        state = PipelineState(phase="development", work_units=(unit_a, unit_b))
        workspace_scope = WorkspaceScope(tmp_path)
        policy_bundle = _make_policy_bundle(max_workers=2)

        verify_calls: list[str] = []

        async def _fake_run_fan_out(**kwargs: object) -> list[object]:
            return [
                PipelineEvent.FAN_OUT_STARTED,
                WorkerCompletedEvent(unit_id="unit-a", exit_code=0),
                WorkerFailedEvent(unit_id="unit-b", exit_code=1, error="no artifact evidence"),
                PipelineEvent.ALL_WORKERS_COMPLETE,
            ]

        async def _fake_run_process_async(
            command: str, args: object = (), **kwargs: object
        ) -> ProcessResult:
            verify_calls.append(command)
            return ProcessResult(command=(command,), returncode=0, stdout="OK", stderr="")

        _patch_infra(monkeypatch)
        monkeypatch.setattr(coordinator, "run_fan_out", _fake_run_fan_out)
        monkeypatch.setattr("ralph.pipeline.runner.run_process_async", _fake_run_process_async)
        monkeypatch.setattr(runner_module.ckpt, "save", lambda _state, *_args, **_kwargs: None)

        runner_module.execute_fan_out_sync(
            effect=effect,
            state=state,
            display=_legacy_display(),
            policy_bundle=policy_bundle,
            workspace_scope=workspace_scope,
        )

        handoff_path = tmp_path / ".agent" / "DEVELOPMENT_RESULT.md"
        assert handoff_path.exists(), (
            "DEVELOPMENT_RESULT.md must be written even when a worker fails"
        )
        content = handoff_path.read_text()
        assert "any_failed: true" in content
        assert "all_succeeded: false" in content

        assert verify_calls == [], (
            f"Verification must not run on partial failure, got: {verify_calls}"
        )
