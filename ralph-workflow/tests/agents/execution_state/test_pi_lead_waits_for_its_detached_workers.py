from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import AgentExecutionState, strategy_for_transport
from ralph.agents.execution_state.pi_worker_runs import PiWorkerRuns
from ralph.agents.idle_watchdog import IdleWatchdog, TimeoutPolicy, WatchdogVerdict
from ralph.agents.idle_watchdog.corroboration_snapshot import CorroborationSnapshot
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.process.child_liveness import ChildLivenessRegistry, classify_child_snapshot
from ralph.process.liveness import DefaultLivenessProbe
from tests.fake_handle import _FakeHandle

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_silent_lead_is_killed_one_idle_limit_after_its_worker_ends": (
        "the old bounds required a stop within 60 s of the end of a worker, which counted the "
        "wait itself as idle time and stopped healthy leads; the stop now follows one idle "
        "limit after the last sign of child work, with the same 60 s tolerance"
    ),
}

_IDLE_SECONDS = 300.0


def _registry(now: Callable[[], float] = time.monotonic) -> ChildLivenessRegistry:
    return ChildLivenessRegistry(
        progress_ttl=45.0,
        heartbeat_ttl=15.0,
        stale_label_ttl=10.0,
        exit_reconcile=5.0,
        now=now,
    )


def _launch_line(run_dir: Path) -> str:
    return json.dumps(
        {
            "type": "tool_execution_end",
            "toolCallId": "call-1",
            "toolName": "subagent",
            "result": {
                "content": [{"type": "text", "text": "Async: reviewer"}],
                "details": {"asyncId": run_dir.name, "asyncDir": str(run_dir), "results": []},
            },
            "isError": False,
        }
    )


def _write_status(run_dir: Path, state: str, last_activity_seconds: float) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    status = {
        "runId": run_dir.name,
        "state": state,
        "startedAt": 0,
        "lastActivityAt": last_activity_seconds * 1000,
    }
    (run_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")


def _quiet_state(run_dir: Path) -> AgentExecutionState:
    registry = _registry()
    strategy = strategy_for_transport(AgentTransport.PI, registry=registry)
    strategy.observe_line(_launch_line(run_dir))
    return strategy.classify_quiet(_FakeHandle(), DefaultLivenessProbe(registry=registry))


def test_a_quiet_lead_with_a_working_worker_is_waiting(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    _write_status(run_dir, "running", time.time())

    assert _quiet_state(run_dir) is AgentExecutionState.WAITING_ON_CHILD


@pytest.mark.parametrize("state", ["complete", "failed", "partial", "paused", "stopped"])
def test_a_quiet_lead_whose_worker_ended_is_not_waiting(tmp_path: Path, state: str) -> None:
    run_dir = tmp_path / "run-1"
    _write_status(run_dir, state, time.time())

    assert _quiet_state(run_dir) is AgentExecutionState.ACTIVE


def test_an_ordinary_tool_result_is_never_taken_for_a_worker(tmp_path: Path) -> None:
    registry = _registry()
    strategy = strategy_for_transport(AgentTransport.PI, registry=registry)
    strategy.observe_line(
        json.dumps({"type": "tool_execution_end", "toolName": "read", "result": {"details": {}}})
    )

    state = strategy.classify_quiet(_FakeHandle(), DefaultLivenessProbe(registry=registry))
    assert state is AgentExecutionState.ACTIVE


def test_a_working_worker_is_counted_by_its_process_id(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    run_dir.mkdir()
    (run_dir / "status.json").write_text(
        json.dumps({"state": "running", "pid": 4242, "lastActivityAt": time.time() * 1000}),
        encoding="utf-8",
    )
    registry = _registry()
    runs = PiWorkerRuns(registry)
    runs.observe_line(_launch_line(run_dir))

    runs.refresh()

    assert registry.active_pids("") == {4242}


def _silent_lead_killed_at(
    run_dir: Path, *, worker_active_until: float, worker_ends_at: float, horizon: float
) -> float | None:
    clock = FakeClock(start=1000.0)
    registry = _registry(clock.monotonic)
    runs = PiWorkerRuns(registry, clock=clock.monotonic)
    _write_status(run_dir, "running", clock.monotonic())
    runs.observe_line(_launch_line(run_dir))

    def classify_quiet() -> AgentExecutionState:
        runs.refresh()
        if registry.snapshot("").active_count > 0:
            return AgentExecutionState.WAITING_ON_CHILD
        return AgentExecutionState.ACTIVE

    def corroborate() -> CorroborationSnapshot:
        return CorroborationSnapshot(
            alive_by=classify_child_snapshot(registry.snapshot("")).alive_by,
            seconds_since_child_progress=runs.seconds_since_progress(),
        )

    watchdog = IdleWatchdog(
        TimeoutPolicy(idle_timeout_seconds=_IDLE_SECONDS), clock, corroborator=corroborate
    )
    watchdog.record_invocation_start()
    watchdog.record_tool_use_activity()
    for elapsed in range(1, int(horizon) + 1):
        clock.advance(1.0)
        if elapsed % 60 == 0:
            state = "running" if elapsed < worker_ends_at else "complete"
            active_at = 1000.0 + min(float(elapsed), worker_active_until)
            _write_status(run_dir, state, active_at)
        if watchdog.evaluate(classify_quiet=classify_quiet) == WatchdogVerdict.FIRE:
            return float(elapsed)
    return None


def test_a_silent_lead_survives_while_its_worker_makes_progress(tmp_path: Path) -> None:
    killed_at = _silent_lead_killed_at(
        tmp_path / "run-1", worker_active_until=1500.0, worker_ends_at=1500.0, horizon=1450.0
    )
    assert killed_at is None


def test_a_silent_lead_is_killed_one_idle_limit_after_its_worker_ends(tmp_path: Path) -> None:
    killed_at = _silent_lead_killed_at(
        tmp_path / "run-1", worker_active_until=900.0, worker_ends_at=900.0, horizon=1500.0
    )
    assert killed_at is not None
    assert 840.0 + _IDLE_SECONDS <= killed_at <= 900.0 + _IDLE_SECONDS + 60.0


def test_a_hung_worker_does_not_keep_a_silent_lead_alive(tmp_path: Path) -> None:
    killed_at = _silent_lead_killed_at(
        tmp_path / "run-1", worker_active_until=60.0, worker_ends_at=9000.0, horizon=1500.0
    )
    assert killed_at is not None
    assert killed_at <= 60.0 + _IDLE_SECONDS + 60.0
