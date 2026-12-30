from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import AgentExecutionState
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WaitingStatusEvent,
    WaitingStatusKind,
    WatchdogFireReason,
    WatchdogVerdict,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.process.child_liveness import AliveBy

if TYPE_CHECKING:
    from collections.abc import Callable

_IDLE = 10.0
_MAX_WAITING = 100.0
_NO_PROGRESS = 50.0


def _waiting() -> AgentExecutionState:
    return AgentExecutionState.WAITING_ON_CHILD


class _Workers:
    def __init__(self, alive_by: AliveBy) -> None:
        self.alive_by = alive_by

    def __call__(self) -> CorroborationSnapshot:
        return CorroborationSnapshot(
            alive_by=self.alive_by, scoped_child_active=True, scoped_child_count=1
        )


def _watchdog(
    workers: _Workers,
    *,
    max_session: float | None,
    listener: Callable[[WaitingStatusEvent], None] | None = None,
) -> tuple[IdleWatchdog, FakeClock]:
    clock = FakeClock()
    policy = TimeoutPolicy(
        idle_timeout_seconds=_IDLE,
        drain_window_seconds=0.0,
        max_waiting_on_child_seconds=_MAX_WAITING,
        max_waiting_on_child_no_progress_seconds=_NO_PROGRESS,
        max_session_seconds=max_session,
        suspect_waiting_on_child_seconds=None,
        os_descendant_only_ceiling_seconds=None,
        os_descendant_only_suspect_seconds=None,
        no_progress_quiet_seconds=None,
        stuck_job_sub_ceiling_seconds=None,
    )
    watchdog = IdleWatchdog(policy, clock, listener=listener, corroborator=workers)
    clock.advance(_IDLE + 1.0)
    return watchdog, clock


def _wait(watchdog: IdleWatchdog, clock: FakeClock, seconds: int) -> WatchdogVerdict:
    verdict = watchdog.evaluate(classify_quiet=_waiting)
    for _ in range(seconds):
        clock.advance(1.0)
        verdict = watchdog.evaluate(classify_quiet=_waiting)
        if verdict == WatchdogVerdict.FIRE:
            break
    return verdict


def test_progressing_workers_may_outlast_the_waiting_ceiling() -> None:
    watchdog, clock = _watchdog(_Workers(AliveBy.FRESH_PROGRESS), max_session=1000.0)

    assert _wait(watchdog, clock, 300) == WatchdogVerdict.WAITING_ON_CHILD


def test_a_quiet_spell_after_long_progress_gets_its_own_full_allowance() -> None:
    workers = _Workers(AliveBy.FRESH_PROGRESS)
    watchdog, clock = _watchdog(workers, max_session=1000.0)
    _wait(watchdog, clock, 300)

    workers.alive_by = AliveBy.STALE_LABEL_ONLY

    assert _wait(watchdog, clock, 40) == WatchdogVerdict.WAITING_ON_CHILD
    assert _wait(watchdog, clock, 20) == WatchdogVerdict.FIRE
    assert watchdog.last_fire_reason == WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG


def test_the_session_ceiling_still_ends_a_lead_with_progressing_workers() -> None:
    watchdog, clock = _watchdog(_Workers(AliveBy.FRESH_PROGRESS), max_session=300.0)

    assert _wait(watchdog, clock, 400) == WatchdogVerdict.FIRE
    assert watchdog.last_fire_reason == WatchdogFireReason.SESSION_CEILING_EXCEEDED


def test_without_a_session_ceiling_the_waiting_ceiling_still_applies() -> None:
    watchdog, clock = _watchdog(_Workers(AliveBy.FRESH_PROGRESS), max_session=None)

    assert _wait(watchdog, clock, 150) == WatchdogVerdict.FIRE
    assert watchdog.last_fire_reason == WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG


def test_the_message_ending_a_wait_reports_the_wait_once() -> None:
    events: list[WaitingStatusEvent] = []
    watchdog, clock = _watchdog(
        _Workers(AliveBy.FRESH_PROGRESS), max_session=1000.0, listener=events.append
    )
    _wait(watchdog, clock, 30)

    watchdog.record_activity()

    exited = [event for event in events if event.kind == WaitingStatusKind.EXITED]
    assert [event.cumulative_seconds for event in exited] == [pytest.approx(30.0)]
