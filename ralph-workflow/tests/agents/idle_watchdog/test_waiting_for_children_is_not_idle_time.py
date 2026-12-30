from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import AgentExecutionState
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WatchdogFireReason,
    WatchdogVerdict,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.process.child_liveness import AliveBy

if TYPE_CHECKING:
    from collections.abc import Callable

_IDLE_LIMIT = 300.0
_POLL_SECONDS = 5.0


def _never(_seconds: float) -> bool:
    return False


def _first_stop(
    *,
    children_busy: Callable[[float], bool],
    child_progress_at: Callable[[float], float | None] = lambda _seconds: None,
    last_event_is_a_tool_result: bool = False,
    until: float,
) -> tuple[float, WatchdogFireReason | None] | None:
    clock = FakeClock()
    started = clock.monotonic()

    def _seconds() -> float:
        return clock.monotonic() - started

    def _corroborate() -> CorroborationSnapshot:
        progress_at = child_progress_at(_seconds())
        return CorroborationSnapshot(
            alive_by=AliveBy.OS_DESCENDANT_BUSY if children_busy(_seconds()) else None,
            seconds_since_child_progress=(
                None if progress_at is None else _seconds() - progress_at
            ),
        )

    def _classify_quiet() -> AgentExecutionState:
        if children_busy(_seconds()):
            return AgentExecutionState.WAITING_ON_CHILD
        return AgentExecutionState.ACTIVE

    watchdog = IdleWatchdog(
        TimeoutPolicy(idle_timeout_seconds=_IDLE_LIMIT, activity_evidence_ttl_seconds=30.0),
        clock,
        corroborator=_corroborate,
    )
    watchdog.record_invocation_start()
    if last_event_is_a_tool_result:
        watchdog.record_tool_result_activity()
    else:
        watchdog.record_activity()
    while _seconds() < until:
        clock.advance(_POLL_SECONDS)
        if watchdog.evaluate(classify_quiet=_classify_quiet) == WatchdogVerdict.FIRE:
            return _seconds(), watchdog.last_fire_reason
    return None


@pytest.mark.parametrize("last_event_is_a_tool_result", [False, True])
def test_the_end_of_a_wait_does_not_turn_the_wait_into_idle_time(
    last_event_is_a_tool_result: bool,
) -> None:
    assert (
        _first_stop(
            children_busy=lambda seconds: seconds < 440,
            last_event_is_a_tool_result=last_event_is_a_tool_result,
            until=440 + _IDLE_LIMIT - 2 * _POLL_SECONDS,
        )
        is None
    )


def test_a_lead_that_stays_silent_after_its_children_stop_is_still_stopped() -> None:
    stop = _first_stop(children_busy=lambda seconds: seconds < 440, until=2000)

    assert stop is not None
    assert stop[0] <= 440 + _IDLE_LIMIT + 2 * _POLL_SECONDS
    assert stop[1] == WatchdogFireReason.NO_OUTPUT_DEADLINE


def test_a_child_that_keeps_working_without_cpu_use_protects_its_lead() -> None:
    assert (
        _first_stop(
            children_busy=_never,
            child_progress_at=lambda seconds: seconds // 100 * 100,
            until=1500,
        )
        is None
    )


def test_a_hang_of_lead_and_children_is_stopped_at_the_idle_limit() -> None:
    stop = _first_stop(children_busy=_never, child_progress_at=lambda _seconds: 0.0, until=2000)

    assert stop is not None
    assert stop[0] <= _IDLE_LIMIT + 2 * _POLL_SECONDS


def test_a_helper_that_wakes_now_and_then_cannot_hide_a_hang() -> None:
    stop = _first_stop(children_busy=lambda seconds: seconds % 60 < 10, until=2000)

    assert stop is not None
    assert stop[0] <= _IDLE_LIMIT * 60 / 50 + 60


def test_waiting_for_a_child_that_never_shows_work_is_idle_time_once_it_is_given_up() -> None:
    clock = FakeClock()
    waiting = AgentExecutionState.WAITING_ON_CHILD
    watchdog = IdleWatchdog(
        TimeoutPolicy(
            idle_timeout_seconds=_IDLE_LIMIT,
            no_progress_quiet_seconds=None,
            no_progress_quiet_heartbeat_ceiling_seconds=None,
        ),
        clock,
        corroborator=CorroborationSnapshot,
    )
    watchdog.record_invocation_start()
    for _ in range(80):
        clock.advance(_POLL_SECONDS)
        assert watchdog.evaluate(classify_quiet=lambda: waiting) != WatchdogVerdict.FIRE

    verdicts = []
    for _ in range(3):
        clock.advance(_POLL_SECONDS)
        verdicts.append(watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE))

    assert WatchdogVerdict.FIRE in verdicts
