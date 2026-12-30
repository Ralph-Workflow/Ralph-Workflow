from __future__ import annotations

from contextlib import contextmanager
from queue import Queue
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.agents.execution_state import AgentExecutionState
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WaitingStatusEvent,
    WaitingStatusKind,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.display.subscriber import PipelineSubscriber
from ralph.pipeline.state import PipelineState
from ralph.process.child_liveness import AliveBy

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from ralph.display.snapshot import PipelineSnapshot

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_number_of_children_is_shown_only_when_it_is_known": (
        "The repeated count line moved to the debug log and the display names the working"
        " subagents in one plain sentence, so the test reads those two places."
    ),
}

_LINE = "subagent activity: "
_WAITING_LINE = "agent waiting on subagent"


@contextmanager
def _activity_lines(marker: str = _LINE, level: str = "INFO") -> Iterator[list[str]]:
    lines: list[str] = []

    def keep(message: str) -> None:
        if marker in message:
            lines.append(message.strip().partition(marker)[2])

    handler = logger.add(keep, level=level, format="{message}")
    try:
        yield lines
    finally:
        logger.remove(handler)


def _waiting_watchdog(
    events: list[WaitingStatusEvent], *, working_children: int = 0
) -> tuple[IdleWatchdog, FakeClock]:
    clock = FakeClock()
    watchdog = IdleWatchdog(
        TimeoutPolicy(
            idle_timeout_seconds=10.0,
            drain_window_seconds=0.0,
            max_waiting_on_child_seconds=10_000.0,
            waiting_status_interval_seconds=30.0,
            suspect_waiting_on_child_seconds=None,
            no_progress_quiet_seconds=None,
        ),
        clock,
        listener=events.append,
        corroborator=lambda: CorroborationSnapshot(
            alive_by=AliveBy.FRESH_PROGRESS,
            scoped_child_active=True,
            scoped_child_count=1,
            working_child_count=working_children,
        ),
    )
    return watchdog, clock


def _wait(watchdog: IdleWatchdog, clock: FakeClock, seconds: int) -> None:
    for _ in range(seconds):
        clock.advance(1.0)
        watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.WAITING_ON_CHILD)


def test_an_unchanged_activity_is_logged_once_while_every_status_still_reports_it() -> None:
    events: list[WaitingStatusEvent] = []
    watchdog, clock = _waiting_watchdog(events)
    watchdog.record_subagent_work(description="text:reading the plan")

    with _activity_lines() as lines:
        _wait(watchdog, clock, 300)

    assert lines == ["text:reading the plan"]
    assert len(events) > 1
    assert {event.subagent_activity for event in events} == {"text:reading the plan"}


def test_undescribed_progress_does_not_log_the_old_activity_again() -> None:
    watchdog, clock = _waiting_watchdog([])
    watchdog.record_subagent_work(description="text:reading the plan")

    with _activity_lines() as lines:
        for _ in range(3):
            _wait(watchdog, clock, 100)
            watchdog.record_subagent_work()

    assert lines == ["text:reading the plan"]


def test_a_new_activity_is_logged_even_when_it_reads_the_same() -> None:
    watchdog, clock = _waiting_watchdog([])

    with _activity_lines() as lines:
        for description in ("tool_use:read", "tool_use:edit", "tool_use:edit"):
            watchdog.record_subagent_work(description=description)
            _wait(watchdog, clock, 100)

    assert lines == ["tool_use:read", "tool_use:edit", "tool_use:edit"]


def _pane_line(event: WaitingStatusEvent, workspace: Path) -> str:
    snapshots: Queue[PipelineSnapshot] = Queue(maxsize=8)
    subscriber = PipelineSubscriber(queue=snapshots, workspace_root=workspace, run_id="run")
    subscriber.notify(PipelineState(phase="development", budget_caps={"iteration": 1}))
    subscriber.record_waiting_status(event)
    line = ""
    while not snapshots.empty():
        line = snapshots.get_nowait().waiting_status_line or line
    return line


@pytest.mark.parametrize(
    ("working_children", "log_start", "pane_label"),
    [
        (3, " (3 alive) for ", "3 subagents are working"),
        (0, " for ", "its background work is making progress"),
    ],
)
def test_the_number_of_children_is_shown_only_when_it_is_known(
    working_children: int, log_start: str, pane_label: str, tmp_path: Path
) -> None:
    events: list[WaitingStatusEvent] = []
    watchdog, clock = _waiting_watchdog(events, working_children=working_children)
    watchdog.record_subagent_work(description="text:reading the plan")

    with _activity_lines(_WAITING_LINE, "DEBUG") as lines:
        _wait(watchdog, clock, 140)

    assert lines
    assert all(line.startswith(log_start) for line in lines)
    progress = [event for event in events if event.kind is WaitingStatusKind.PROGRESS]
    assert progress
    assert pane_label in _pane_line(progress[-1], tmp_path)
