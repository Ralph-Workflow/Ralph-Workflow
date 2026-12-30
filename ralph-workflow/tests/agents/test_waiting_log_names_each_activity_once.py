from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from loguru import logger

from ralph.agents.execution_state import AgentExecutionState
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WaitingStatusEvent,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.process.child_liveness import AliveBy

if TYPE_CHECKING:
    from collections.abc import Iterator

_LINE = "subagent activity: "


@contextmanager
def _activity_lines() -> Iterator[list[str]]:
    lines: list[str] = []

    def keep(message: str) -> None:
        if _LINE in message:
            lines.append(message.strip().partition(_LINE)[2])

    handler = logger.add(keep, level="INFO", format="{message}")
    try:
        yield lines
    finally:
        logger.remove(handler)


def _waiting_watchdog(events: list[WaitingStatusEvent]) -> tuple[IdleWatchdog, FakeClock]:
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
            alive_by=AliveBy.FRESH_PROGRESS, scoped_child_active=True, scoped_child_count=1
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
