from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Protocol

import pytest

from ralph.agents.execution_state.agy_worker_runs import AgyWorkerRuns
from ralph.agents.execution_state.pi_worker_runs import PiWorkerRuns
from ralph.agents.timeout_clock import FakeClock
from ralph.process.child_liveness import ChildLivenessRegistry

if TYPE_CHECKING:
    from pathlib import Path

_SET_BACK = 600.0


class _Children(Protocol):
    def quiet_seconds(self) -> float | None: ...

    def write(self, name: str) -> None: ...


class _Clocks:
    def __init__(self) -> None:
        self.steady = FakeClock(start=5000.0)
        self.offset = 1_000_000.0

    def wall(self) -> float:
        return self.steady.monotonic() + self.offset


def _registry(clocks: _Clocks) -> ChildLivenessRegistry:
    return ChildLivenessRegistry(
        progress_ttl=45.0,
        heartbeat_ttl=15.0,
        stale_label_ttl=10.0,
        exit_reconcile=5.0,
        now=clocks.steady.monotonic,
    )


def _agy_launch(name: str, transcript: Path) -> str:
    subagent = {"conversation_id": name, "log_uri": transcript.as_uri()}
    step = {"step_type": "subagent", "subagent_info": {"subagents": [subagent]}}
    return json.dumps({"step_update": step})


class _AgyChildren:
    def __init__(self, folder: Path, clocks: _Clocks) -> None:
        self._folder = folder
        self._clocks = clocks
        self._runs = AgyWorkerRuns(
            _registry(clocks), clock=clocks.wall, monotonic=clocks.steady.monotonic
        )

    def write(self, name: str) -> None:
        transcript = self._folder / name / "logs" / "transcript"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        with transcript.open("a") as stream:
            stream.write('{"type": "PLANNER_RESPONSE", "tool_calls": [{}]}\n')
        os.utime(transcript, (self._clocks.wall(), self._clocks.wall()))
        self._runs.observe_line(_agy_launch(name, transcript))

    def quiet_seconds(self) -> float | None:
        self._runs.refresh()
        return self._runs.quiet_seconds()


class _PiChildren:
    def __init__(self, folder: Path, clocks: _Clocks) -> None:
        self._folder = folder
        self._clocks = clocks
        self._runs = PiWorkerRuns(
            _registry(clocks), clock=clocks.wall, monotonic=clocks.steady.monotonic
        )

    def write(self, name: str) -> None:
        run_dir = self._folder / name
        run_dir.mkdir(exist_ok=True)
        status = {"state": "running", "lastActivityAt": self._clocks.wall() * 1000}
        (run_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
        result = {"details": {"asyncDir": str(run_dir)}}
        self._runs.observe_line(json.dumps({"type": "tool_execution_end", "result": result}))

    def quiet_seconds(self) -> float | None:
        self._runs.refresh()
        return self._runs.quiet_seconds()


@pytest.fixture
def clocks() -> _Clocks:
    return _Clocks()


@pytest.fixture(params=[_AgyChildren, _PiChildren])
def children(request: pytest.FixtureRequest, tmp_path: Path, clocks: _Clocks) -> _Children:
    kind: type[_AgyChildren | _PiChildren] = request.param
    return kind(tmp_path, clocks)


def test_no_child_has_no_quiet_time(children: _Children) -> None:
    assert children.quiet_seconds() is None


def test_an_earlier_write_counts_from_when_it_was_written(
    children: _Children, clocks: _Clocks
) -> None:
    children.write("one")
    children.quiet_seconds()
    clocks.steady.advance(20.0)
    children.write("one")
    clocks.steady.advance(10.0)

    assert children.quiet_seconds() == pytest.approx(10.0, abs=0.01)


@pytest.mark.parametrize("step", [-_SET_BACK, _SET_BACK])
def test_a_clock_change_leaves_the_quiet_time_alone(
    children: _Children, clocks: _Clocks, step: float
) -> None:
    children.write("one")
    children.quiet_seconds()
    clocks.offset += step
    clocks.steady.advance(30.0)
    soon = children.quiet_seconds()
    clocks.steady.advance(300.0)

    assert soon == pytest.approx(30.0, abs=0.01)
    assert children.quiet_seconds() == pytest.approx(330.0, abs=0.01)


def test_work_after_the_clock_was_set_back_is_seen(children: _Children, clocks: _Clocks) -> None:
    children.write("one")
    children.write("two")
    children.quiet_seconds()
    clocks.offset -= _SET_BACK
    clocks.steady.advance(100.0)
    children.write("two")

    assert children.quiet_seconds() == pytest.approx(0.0, abs=0.01)


def test_a_command_log_that_vanishes_is_no_work(tmp_path: Path, clocks: _Clocks) -> None:
    transcript = tmp_path / "one" / "logs" / "transcript"
    log = tmp_path / "one" / "tasks" / "task-1.log"
    for path in (transcript, log):
        path.parent.mkdir(parents=True)
    started = "Tool is running as a background task with task id: one/task-1"
    transcript.write_text(json.dumps({"status": "RUNNING", "content": started}) + "\n")
    log.write_text("building\n")
    for path, age in ((transcript, 20.0), (log, 0.0)):
        os.utime(path, (clocks.wall() - age, clocks.wall() - age))
    runs = AgyWorkerRuns(_registry(clocks), clock=clocks.wall, monotonic=clocks.steady.monotonic)
    runs.observe_line(_agy_launch("one", transcript))
    runs.refresh()
    runs.quiet_seconds()
    clocks.steady.advance(300.0)
    runs.quiet_seconds()
    clocks.steady.advance(5.0)
    log.unlink()

    assert runs.quiet_seconds() == pytest.approx(305.0, abs=0.01)
