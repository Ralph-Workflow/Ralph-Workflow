from __future__ import annotations

import pytest

from ralph.agents.execution_state import AgentExecutionState, strategy_for_transport
from ralph.agents.idle_watchdog import (
    IdleWatchdog,
    TimeoutPolicy,
    WatchdogFireReason,
    WatchdogVerdict,
)
from ralph.agents.invoke import (
    IdleStreamTimeoutError,
    ProcessLineReader,
    ProcessReaderCtx,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from tests.agents.idle_watchdog._real_session_extracts import (
    codex_failed_image_batch,
    opencode_invalid_call_loop,
)

_POLICY = TimeoutPolicy(
    idle_timeout_seconds=300.0,
    max_session_seconds=None,
    repeated_error_consecutive_threshold=5,
    repeated_error_window_count=8,
    repeated_error_window_seconds=600.0,
    activity_evidence_ttl_seconds=30.0,
)


class _EndedProcess:
    stdin = None
    pid: int | None = None

    def __init__(self, lines: list[str]) -> None:
        self.stdout = iter(lines)

    def poll(self) -> int | None:
        return 0

    def terminate(self, *, grace_period_s: float = 0.5, **_kwargs: object) -> None:
        del grace_period_s

    def descendant_snapshot(self) -> tuple[int, float | None]:
        return (0, None)


def _replay(transport: AgentTransport, lines: list[str], seconds_per_line: float) -> int:
    clock = FakeClock()
    ctx = ProcessReaderCtx(
        config=AgentConfig(cmd="agent", transport=transport),
        policy=_POLICY,
        execution_strategy=strategy_for_transport(transport),
        liveness_probe=None,
        waiting_listener=None,
        monitor=None,
        workspace_path=None,
    )
    count = 0
    for _ in ProcessLineReader(_EndedProcess(lines), ctx, clock).read_lines():
        clock.advance(seconds_per_line)
        count += 1
    return count


@pytest.mark.parametrize("seconds_per_line", [0.2, 1.0, 3.0, 5.0])
def test_a_batch_of_different_calls_that_fail_alike_does_not_stop_the_agent(
    seconds_per_line: float,
) -> None:
    lines = codex_failed_image_batch()

    assert _replay(AgentTransport.CODEX, lines, seconds_per_line) == len(lines)


@pytest.mark.parametrize("seconds_per_line", [1.0, 3.0])
def test_the_real_invalid_call_loop_is_stopped(seconds_per_line: float) -> None:
    lines = opencode_invalid_call_loop()

    with pytest.raises(IdleStreamTimeoutError, match="repeated the same invalid tool call"):
        _replay(AgentTransport.OPENCODE, lines, seconds_per_line)


def _seconds_until_stopped(distinct_calls: int, *, seconds_per_call: float) -> float:
    clock = FakeClock()
    watchdog = IdleWatchdog(_POLICY, clock)
    for index in range(1000):
        call = {"path": f"image-{index % distinct_calls}"}
        watchdog.record_tool_call_activity("read_media", call, call_id=f"call_{index}")
        watchdog.record_error_activity("Unexpected response type")
        watchdog.record_tool_result_activity()
        clock.advance(seconds_per_call)
        verdict = watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE)
        if verdict is WatchdogVerdict.FIRE:
            assert watchdog.last_fire_reason is WatchdogFireReason.REPEATED_ERROR_LOOP
            return clock.monotonic()
    raise AssertionError("the recurring error was never stopped")


def test_the_same_calls_failing_again_and_again_are_stopped_within_six_minutes() -> None:
    assert _seconds_until_stopped(6, seconds_per_call=5.0) <= 360.0


def test_ever_different_calls_with_the_same_error_are_stopped_within_sixteen_minutes() -> None:
    stopped_after = _seconds_until_stopped(1000, seconds_per_call=5.0)

    assert 360.0 < stopped_after <= 960.0


def test_an_error_that_stopped_recurring_does_not_stop_a_slow_agent() -> None:
    clock = FakeClock()
    watchdog = IdleWatchdog(_POLICY, clock)
    for index in range(6):
        watchdog.record_tool_call_activity("read_media", {"path": index}, call_id=f"bad_{index}")
        watchdog.record_error_activity("Unexpected response type")
    for tool in ("build", "test", "lint"):
        watchdog.record_tool_call_activity(tool, {}, call_id=tool)
        for _ in range(20):
            clock.advance(20.0)
            watchdog.record_tool_use_activity()
            watchdog.record_mcp_tool_call(tool_name=tool)
            assert (
                watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE)
                is WatchdogVerdict.CONTINUE
            )


def test_an_identical_call_that_keeps_failing_is_stopped_at_once() -> None:
    clock = FakeClock()
    watchdog = IdleWatchdog(_POLICY, clock)
    for index in range(5):
        watchdog.record_tool_call_activity("read_media", {"path": "a"}, call_id=f"call_{index}")
        watchdog.record_error_activity("Unexpected response type")
        watchdog.record_tool_result_activity()
        clock.advance(1.0)

    assert (
        watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE) is WatchdogVerdict.FIRE
    )
    assert watchdog.last_fire_reason is WatchdogFireReason.REPEATED_ERROR_LOOP


def test_an_error_burst_older_than_the_window_does_not_count_against_a_new_one() -> None:
    clock = FakeClock()
    watchdog = IdleWatchdog(_POLICY, clock)
    for burst in range(2):
        for index in range(6):
            call = {"path": f"{burst}-{index}"}
            watchdog.record_tool_call_activity("read_media", call, call_id=f"{burst}-{index}")
            watchdog.record_error_activity("Unexpected response type")
            assert (
                watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE)
                is WatchdogVerdict.CONTINUE
            )
        clock.advance(1200.0)


def test_an_error_now_and_then_does_not_stop_an_agent_that_keeps_doing_new_work() -> None:
    clock = FakeClock()
    watchdog = IdleWatchdog(_POLICY, clock)
    for index in range(400):
        call_id = f"call_{index}"
        watchdog.record_tool_call_activity("read_file", {"path": index}, call_id=call_id)
        clock.advance(1.0)
        watchdog.record_tool_result_activity(call_id=call_id)
        if index % 4 == 3:
            watchdog.record_error_activity("Unexpected response type")
        clock.advance(5.0)
        assert (
            watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE)
            is WatchdogVerdict.CONTINUE
        )
