from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import AgentExecutionState
from ralph.agents.execution_state.agy_worker_runs import AgyWorkerRuns
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WatchdogFireReason,
    WatchdogVerdict,
)
from ralph.agents.invoke.busy_descendants import (
    alive_by_with_busy_descendants,
    alive_by_with_child_tasks,
    quiet_state_with_busy_descendants,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.process.child_liveness import AliveBy, ChildLivenessRegistry, classify_child_snapshot
from ralph.timeout_defaults import (
    IDLE_TIMEOUT_SECONDS,
    MAX_SESSION_SECONDS,
    MAX_WAITING_ON_CHILD_SECONDS,
)

if TYPE_CHECKING:
    from pathlib import Path

_CHILD = "0b5f"
_COMMAND = f"{_CHILD}/task-36"
_PROCESS = 4711
_WAITING_ANSWER = {"type": "PLANNER_RESPONSE", "status": "DONE", "content": "Waiting for it."}
_CALLS_A_TOOL = {
    "type": "PLANNER_RESPONSE",
    "status": "DONE",
    "tool_calls": [{"name": "run_command"}],
}
_COMMAND_STARTED = {
    "type": "GENERIC",
    "status": "RUNNING",
    "content": "Created At: 2026-12-30T04:48:59-08:00\n"
    f"Tool is running as a background task with task id: {_COMMAND}\n"
    "Task Description: run the suite",
}
_COMMAND_ENDS = [
    pytest.param(
        {
            "type": "SYSTEM_MESSAGE",
            "status": "DONE",
            "content": f'sender={_COMMAND} content=Task id "{_COMMAND}" finished with result:\nok',
        },
        id="finished",
    ),
    pytest.param(
        {
            "type": "SYSTEM_MESSAGE",
            "status": "DONE",
            "content": f'sender={_COMMAND} content=Task id "{_COMMAND}" was canceled with result:',
        },
        id="cancelled-by-the-program",
    ),
    pytest.param(
        {"type": "GENERIC", "status": "DONE", "content": f'Task "{_COMMAND}" cancelled.'},
        id="cancelled-by-the-child",
    ),
]


class _Child:
    def __init__(self, root: Path) -> None:
        self.clock = FakeClock(start=1000.0)
        self.registry = ChildLivenessRegistry(
            progress_ttl=45.0,
            heartbeat_ttl=15.0,
            stale_label_ttl=10.0,
            exit_reconcile=5.0,
            now=self.clock.monotonic,
        )
        self.owner_of_process = {_PROCESS: _CHILD}
        self.runs = AgyWorkerRuns(
            self.registry,
            clock=self.clock.monotonic,
            conversation_of=self.owner_of_process.get,
        )
        self.transcript = root / _CHILD / "logs" / "transcript.jsonl"
        self.output = root / _CHILD / "tasks" / "task-36.log"
        for file in (self.transcript, self.output):
            file.parent.mkdir(parents=True)
            file.touch()
            os.utime(file, (self.clock.monotonic(), self.clock.monotonic()))
        subagent = {"conversation_id": _CHILD, "log_uri": self.transcript.as_uri()}
        step = {
            "conversation_id": "lead",
            "step_type": "subagent",
            "subagent_info": {"subagents": [subagent]},
        }
        self.runs.observe_line(json.dumps({"event": "step_update", "step_update": step}))

    def _append(self, file: Path, line: str) -> None:
        with file.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
        now = self.clock.monotonic()
        os.utime(file, (now, now))

    def writes(self, *entries: dict[str, object]) -> None:
        for entry in entries:
            self._append(self.transcript, json.dumps(entry))

    def command_prints(self) -> None:
        self._append(self.output, "still at it")

    def alive_by(self) -> AliveBy | None:
        self.runs.refresh()
        return classify_child_snapshot(self.registry.snapshot("")).alive_by


@pytest.fixture
def child(tmp_path: Path) -> _Child:
    return _Child(tmp_path)


def test_a_child_that_waits_for_its_own_command_is_working(child: _Child) -> None:
    child.writes(_COMMAND_STARTED, _WAITING_ANSWER)

    assert child.runs.any_working()
    assert child.runs.working_count() == 1
    assert child.alive_by() is AliveBy.FRESH_PROGRESS


@pytest.mark.parametrize("command_end", _COMMAND_ENDS)
def test_an_answer_after_the_command_ended_is_final(
    child: _Child, command_end: dict[str, object]
) -> None:
    child.writes(_COMMAND_STARTED, _WAITING_ANSWER)
    child.runs.refresh()
    child.writes(command_end, _WAITING_ANSWER)

    assert not child.runs.any_working()
    assert child.alive_by() is None


def test_the_end_of_one_command_does_not_end_the_wait_for_another(child: _Child) -> None:
    other = json.loads(json.dumps(_COMMAND_STARTED).replace("task-36", "task-3"))
    child.writes(_COMMAND_STARTED, other, _WAITING_ANSWER)
    child.writes(
        {"type": "SYSTEM_MESSAGE", "content": f'Task id "{_CHILD}/task-3" finished with result:'},
        _WAITING_ANSWER,
    )

    assert child.runs.any_working()


def test_a_command_started_long_before_the_answer_is_not_forgotten(child: _Child) -> None:
    child.writes(_COMMAND_STARTED, {"type": "GENERIC", "content": "x" * 200_000}, _WAITING_ANSWER)

    assert child.runs.any_working()


def test_a_quoted_start_message_is_not_a_command(child: _Child) -> None:
    child.writes({**_COMMAND_STARTED, "status": "DONE"}, _WAITING_ANSWER)

    assert not child.runs.any_working()


def test_output_of_the_command_is_progress_of_the_child(child: _Child) -> None:
    child.writes(_COMMAND_STARTED, _WAITING_ANSWER)
    child.runs.refresh()
    child.clock.advance(IDLE_TIMEOUT_SECONDS)
    assert child.alive_by() is None

    child.command_prints()

    assert child.alive_by() is AliveBy.FRESH_PROGRESS
    assert child.runs.any_working()
    assert child.runs.seconds_since_progress() == 0.0


def test_a_silent_command_counts_while_its_own_process_is_busy(child: _Child) -> None:
    child.writes(_COMMAND_STARTED, _WAITING_ANSWER)
    child.runs.refresh()
    child.clock.advance(IDLE_TIMEOUT_SECONDS)
    child.runs.observe_processes(live=frozenset(), busy=frozenset())
    assert not child.runs.any_working()
    assert child.alive_by() is None

    child.runs.observe_processes(live=frozenset({_PROCESS}), busy=frozenset({_PROCESS}))

    assert child.runs.any_working()
    assert child.runs.seconds_since_progress() == 0.0
    assert child.alive_by() is AliveBy.FRESH_PROGRESS


@pytest.mark.parametrize("owner", [None, "lead", "another-child"])
def test_a_busy_process_of_someone_else_does_not_count(child: _Child, owner: str | None) -> None:
    child.writes(_COMMAND_STARTED, _WAITING_ANSWER)
    child.runs.refresh()
    child.clock.advance(IDLE_TIMEOUT_SECONDS)
    child.owner_of_process.clear()
    if owner is not None:
        child.owner_of_process[_PROCESS] = owner

    child.runs.observe_processes(live=frozenset({_PROCESS}), busy=frozenset({_PROCESS}))

    assert not child.runs.any_working()
    assert child.alive_by() is None


def test_a_busy_process_does_not_reopen_a_child_that_has_finished(child: _Child) -> None:
    child.writes(_WAITING_ANSWER)
    child.runs.refresh()

    child.runs.observe_processes(live=frozenset({_PROCESS}), busy=frozenset({_PROCESS}))

    assert not child.runs.any_working()
    assert child.alive_by() is None


def _task_started(name: str, description: str) -> dict[str, object]:
    return {
        "type": "GENERIC",
        "status": "RUNNING",
        "created_at": "1970-01-01T00:16:40Z",
        "content": "Created At: 1970-01-01T00:16:40Z\n"
        f"Tool is running as a background task with task id: {_CHILD}/{name}\n"
        f"Task Description: {description}",
    }


def _message_from(name: str, text: str) -> dict[str, object]:
    return {
        "type": "SYSTEM_MESSAGE",
        "status": "DONE",
        "content": f"<SYSTEM_MESSAGE>\n[Message] timestamp=1970-01-01T00:16:50Z "
        f"sender={_CHILD}/{name} priority=MESSAGE_PRIORITY_HIGH content={text}\n",
    }


def test_a_timer_that_fired_is_no_longer_waited_for(child: _Child) -> None:
    child.writes(_task_started("task-14", "Timer: 10m, Prompt: look again"), _WAITING_ANSWER)
    assert child.runs.any_working()

    child.writes(_message_from("task-14", "look again"), _WAITING_ANSWER)

    assert not child.runs.any_working()


@pytest.mark.parametrize(
    ("duration", "seconds"), [("45s", 45.0), ("10m", 600.0), ("1h2m3s", 3723.0), ("1.5s", 1.5)]
)
def test_a_timer_that_was_cancelled_silently_is_waited_for_only_until_it_is_due(
    child: _Child, duration: str, seconds: float
) -> None:
    child.writes(_task_started("task-14", f"Timer: {duration}, Prompt: look"), _WAITING_ANSWER)
    child.clock.advance(seconds - 1.0)
    child.command_prints()
    child.writes(_WAITING_ANSWER)
    assert child.runs.any_working()

    child.clock.advance(1.0)

    assert not child.runs.any_working()


def test_a_repeating_timer_stays_open_when_it_fires(child: _Child) -> None:
    child.writes(_task_started("task-9", "Cron: */5 * * * *, Prompt: tick"), _WAITING_ANSWER)
    child.writes(_message_from("task-9", "tick"), _WAITING_ANSWER)
    child.writes(_message_from("task-9", "tick"), _WAITING_ANSWER)

    assert child.runs.any_working()


@pytest.mark.parametrize(
    "text",
    [
        "Background command is still running after 600s: run the suite",
        "The command appears to be waiting for input: run the suite",
    ],
)
def test_a_message_about_a_running_command_does_not_close_it(child: _Child, text: str) -> None:
    child.writes(_COMMAND_STARTED, _WAITING_ANSWER)
    child.writes(_message_from("task-36", text), _message_from("task-36", text), _WAITING_ANSWER)

    assert child.runs.any_working()


def test_a_busy_leftover_of_a_child_that_only_has_a_repeating_timer_is_not_progress(
    child: _Child,
) -> None:
    child.writes(_task_started("task-9", "Cron: */5 * * * *, Prompt: tick"), _WAITING_ANSWER)
    child.runs.refresh()
    child.clock.advance(IDLE_TIMEOUT_SECONDS)

    child.runs.observe_processes(live=frozenset({_PROCESS}), busy=frozenset({_PROCESS}))

    assert child.alive_by() is None
    assert child.runs.any_task_has_a_live_process()


def test_a_queued_command_is_shown_but_is_not_progress(child: _Child) -> None:
    child.writes(_COMMAND_STARTED, _WAITING_ANSWER)
    child.runs.refresh()
    child.clock.advance(IDLE_TIMEOUT_SECONDS)

    child.runs.observe_processes(live=frozenset({_PROCESS}), busy=frozenset())

    assert child.runs.any_task_has_a_live_process()
    assert child.runs.working_count() == 1
    assert not child.runs.any_working()
    assert child.runs.seconds_since_progress() == IDLE_TIMEOUT_SECONDS
    alive_by = alive_by_with_child_tasks(child.alive_by(), child.runs.any_task_has_a_live_process)
    assert alive_by is AliveBy.CHILD_TASK_ALIVE


def test_a_live_process_without_an_open_task_proves_nothing(child: _Child) -> None:
    child.writes(_WAITING_ANSWER)

    child.runs.observe_processes(live=frozenset({_PROCESS}), busy=frozenset())

    assert not child.runs.any_task_has_a_live_process()


def _stopped_after(
    child: _Child,
    *,
    command_prints_every: float | None,
    busy_seconds: float = 0.0,
    alive_seconds: float = 0.0,
) -> tuple[float, WatchdogFireReason | None]:
    def busy() -> bool:
        return elapsed <= busy_seconds

    def classify_quiet() -> AgentExecutionState:
        child.runs.observe_processes(
            live=frozenset({_PROCESS} if busy() or elapsed <= alive_seconds else ()),
            busy=frozenset({_PROCESS} if busy() else ()),
        )
        child.runs.refresh()
        active = (
            child.registry.snapshot("").active_count > 0 or child.runs.any_task_has_a_live_process()
        )
        reported = AgentExecutionState.WAITING_ON_CHILD if active else AgentExecutionState.ACTIVE
        return quiet_state_with_busy_descendants(reported, busy)

    def corroborate() -> CorroborationSnapshot:
        alive_by = alive_by_with_busy_descendants(child.alive_by(), busy)
        return CorroborationSnapshot(
            alive_by=alive_by_with_child_tasks(alive_by, child.runs.any_task_has_a_live_process),
            children_working=child.runs.any_working(),
            seconds_since_child_progress=child.runs.seconds_since_progress(),
        )

    elapsed = 0.0
    child.writes(_COMMAND_STARTED, _WAITING_ANSWER)
    policy = TimeoutPolicy(
        idle_timeout_seconds=IDLE_TIMEOUT_SECONDS, max_session_seconds=MAX_SESSION_SECONDS
    )
    watchdog = IdleWatchdog(policy, child.clock, corroborator=corroborate)
    watchdog.record_invocation_start()
    watchdog.record_activity()
    step = 5.0
    while elapsed < 2 * MAX_SESSION_SECONDS:
        child.clock.advance(step)
        elapsed += step
        if command_prints_every is not None and elapsed % command_prints_every == 0:
            child.command_prints()
        if watchdog.evaluate(classify_quiet=classify_quiet) is WatchdogVerdict.FIRE:
            return elapsed, watchdog.last_fire_reason
    return 0.0, None


@pytest.mark.parametrize("command_prints_every", [30.0, 75.0, 240.0])
def test_a_lead_is_not_stopped_while_the_command_of_its_child_prints(
    child: _Child, command_prints_every: float
) -> None:
    stopped, reason = _stopped_after(child, command_prints_every=command_prints_every)

    assert reason is WatchdogFireReason.SESSION_CEILING_EXCEEDED
    assert stopped > MAX_WAITING_ON_CHILD_SECONDS


def test_a_lead_whose_child_waits_for_a_silent_idle_command_is_still_stopped(
    child: _Child,
) -> None:
    stopped, reason = _stopped_after(child, command_prints_every=None)

    assert reason is WatchdogFireReason.NO_OUTPUT_DEADLINE
    assert IDLE_TIMEOUT_SECONDS <= stopped < 2 * IDLE_TIMEOUT_SECONDS


def test_a_silent_busy_command_is_limited_by_the_session_ceiling(child: _Child) -> None:
    stopped, reason = _stopped_after(
        child, command_prints_every=None, busy_seconds=2 * MAX_SESSION_SECONDS
    )

    assert reason is WatchdogFireReason.SESSION_CEILING_EXCEEDED
    assert stopped <= MAX_SESSION_SECONDS + IDLE_TIMEOUT_SECONDS


def test_a_command_that_hangs_after_long_work_stops_the_lead_one_idle_limit_later(
    child: _Child,
) -> None:
    worked = MAX_WAITING_ON_CHILD_SECONDS + 600.0
    stopped, reason = _stopped_after(child, command_prints_every=None, busy_seconds=worked)

    assert reason is WatchdogFireReason.NO_OUTPUT_DEADLINE
    assert worked + IDLE_TIMEOUT_SECONDS <= stopped <= worked + IDLE_TIMEOUT_SECONDS + 60.0


@pytest.mark.parametrize("queued", [605.0, 1200.0, 1795.0])
def test_a_lead_survives_while_the_command_of_its_child_queues(
    child: _Child, queued: float
) -> None:
    stopped, reason = _stopped_after(child, command_prints_every=None, alive_seconds=queued)

    assert reason is WatchdogFireReason.NO_OUTPUT_DEADLINE
    assert queued < stopped <= queued + IDLE_TIMEOUT_SECONDS + 60.0


def test_a_command_that_queues_for_ever_uses_up_the_waiting_allowance(child: _Child) -> None:
    stopped, reason = _stopped_after(
        child, command_prints_every=None, alive_seconds=2 * MAX_SESSION_SECONDS
    )

    assert reason is WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG
    assert stopped <= MAX_WAITING_ON_CHILD_SECONDS + IDLE_TIMEOUT_SECONDS + 60.0
