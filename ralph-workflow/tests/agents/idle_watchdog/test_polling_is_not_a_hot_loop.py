from __future__ import annotations

import json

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

_POLICY = TimeoutPolicy(
    idle_timeout_seconds=300.0,
    max_session_seconds=None,
    repeated_error_consecutive_threshold=5,
    repeated_error_window_count=8,
    repeated_error_window_seconds=600.0,
    activity_evidence_ttl_seconds=30.0,
)

_Timeline = list[tuple[float, str]]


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


def _codex_item(event: str, **item: object) -> str:
    return json.dumps({"type": f"item.{event}", "item": item})


def _codex_poll(index: int, seconds: float) -> _Timeline:
    command = {"id": f"c{index}", "type": "command_execution", "command": "sleep 15; test -f ready"}
    return [
        (seconds, _codex_item("started", **command)),
        (2.0, _codex_item("completed", **command, exit_code=1, status="failed")),
    ]


def _codex_poll_whose_wrapper_ends_first(index: int, seconds: float) -> _Timeline:
    wrapper = {"id": f"w{index}", "type": "tool_call", "tool": "exec"}
    started, completed = _codex_poll(index, seconds)
    return [
        (0.0, _codex_item("started", **wrapper)),
        (0.1, started[1]),
        (seconds, _codex_item("completed", **wrapper)),
        completed,
    ]


def _codex_unsuccessful_wait(index: int, seconds: float) -> _Timeline:
    call = {
        "id": f"m{index}",
        "type": "mcp_tool_call",
        "tool": "job_status",
        "arguments": {"job_id": "j"},
    }
    failure = {"status": "failed", "error": {"message": "not ready"}}
    return [
        (seconds, _codex_item("started", **call)),
        (2.0, _codex_item("completed", **call, **failure)),
    ]


def _agy_poll(index: int, seconds: float) -> _Timeline:
    step = {
        "step_index": index,
        "step_type": "tool",
        "tool_name": "command_status",
        "tool_info": {"name": "command_status", "parameters": {"CommandId": "c1"}},
    }
    return [
        (seconds, json.dumps({"event": "step_update", "step_update": {**step, "state": "ACTIVE"}})),
        (2.0, json.dumps({"event": "step_update", "step_update": {**step, "state": "DONE"}})),
    ]


def _opencode_poll(index: int, seconds: float) -> _Timeline:
    state = {
        "status": "completed",
        "input": {"command": "sleep 15; cat status"},
        "output": "building",
        "time": {"start": 1_000_000, "end": 1_000_000 + int(seconds * 1000)},
    }
    part = {"type": "tool", "tool": "bash", "callID": f"c{index}", "state": state}
    return [(seconds + 2.0, json.dumps({"type": "tool_use", "part": part}))]


def _claude_poll(index: int, seconds: float) -> _Timeline:
    call = {
        "type": "tool_use",
        "id": f"t{index}",
        "name": "Bash",
        "input": {"command": "sleep 15; cat status"},
    }
    result = {"type": "tool_result", "tool_use_id": f"t{index}", "content": "building"}
    return [
        (seconds, json.dumps({"type": "assistant", "message": {"content": [call]}})),
        (2.0, json.dumps({"type": "user", "message": {"content": [result]}})),
    ]


def _pi_poll(index: int, seconds: float) -> _Timeline:
    call = {"toolCallId": f"p{index}", "toolName": "bash"}
    args = {"command": "sleep 15; cat status"}
    return [
        (seconds, json.dumps({"type": "tool_execution_start", **call, "args": args})),
        (2.0, json.dumps({"type": "tool_execution_end", **call, "result": {}, "isError": False})),
    ]


def _pi_unsuccessful_poll(index: int, seconds: float) -> _Timeline:
    started, (pause, ended) = _pi_poll(index, seconds)
    result = {"content": [{"type": "text", "text": "not ready"}]}
    failed = {**json.loads(ended), "isError": True, "result": result}
    return [started, (pause, json.dumps(failed))]


_POLLS = {
    "codex": (AgentTransport.CODEX, _codex_poll),
    "codex-wrapper": (AgentTransport.CODEX, _codex_poll_whose_wrapper_ends_first),
    "antigravity": (AgentTransport.AGY, _agy_poll),
    "opencode": (AgentTransport.OPENCODE, _opencode_poll),
    "claude": (AgentTransport.CLAUDE, _claude_poll),
    "pi": (AgentTransport.PI, _pi_poll),
}
_FAILING_POLLS = {
    "codex-not-ready": (AgentTransport.CODEX, _codex_unsuccessful_wait),
    "pi-not-ready": (AgentTransport.PI, _pi_unsuccessful_poll),
}


def _is_stopped(name: str, *, seconds_per_call: float, calls: int) -> bool:
    transport, poll = {**_POLLS, **_FAILING_POLLS}[name]
    timeline = [step for index in range(calls) for step in poll(index, seconds_per_call)]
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
    reader = ProcessLineReader(_EndedProcess([line for _, line in timeline]), ctx, clock)
    pauses = iter([pause for pause, _ in timeline])
    try:
        for _ in reader.read_lines():
            clock.advance(next(pauses))
    except IdleStreamTimeoutError as stopped:
        assert "repeated the same" in str(stopped)
        return True
    return False


@pytest.mark.parametrize("name", _POLLS)
def test_repeating_a_slow_call_is_not_a_hot_loop(name: str) -> None:
    assert not _is_stopped(name, seconds_per_call=5.0, calls=12)


def test_an_agent_may_poll_a_slow_job_for_an_hour_and_no_longer() -> None:
    assert not _is_stopped("codex", seconds_per_call=240.0, calls=15)
    assert _is_stopped("codex", seconds_per_call=240.0, calls=16)


@pytest.mark.parametrize("name", _FAILING_POLLS)
def test_a_slow_call_that_keeps_failing_is_stopped_after_a_quarter_of_an_hour(name: str) -> None:
    assert not _is_stopped(name, seconds_per_call=120.0, calls=8)
    assert _is_stopped(name, seconds_per_call=120.0, calls=9)


@pytest.mark.parametrize("name", ["codex", "antigravity", "opencode", "claude", "pi"])
def test_the_same_instant_call_is_still_stopped_at_the_fifth_repeat(name: str) -> None:
    assert not _is_stopped(name, seconds_per_call=0.01, calls=4)
    assert _is_stopped(name, seconds_per_call=0.01, calls=5)


def test_an_instant_check_between_slow_waits_is_polling() -> None:
    clock = FakeClock()
    watchdog = IdleWatchdog(_POLICY, clock)
    for index in range(60):
        for tool, seconds in (("sleep", 20.0), ("cat", 0.01)):
            watchdog.record_tool_call_activity(tool, {"for": "job"}, call_id=f"{tool}{index}")
            clock.advance(seconds)
            watchdog.record_tool_result_activity(call_id=f"{tool}{index}")
            assert (
                watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE)
                is WatchdogVerdict.CONTINUE
            )


@pytest.mark.parametrize("thinking_seconds", [35.0, 120.0, 290.0])
def test_an_agent_may_think_quietly_after_a_batch_of_errors(thinking_seconds: float) -> None:
    clock = FakeClock()
    watchdog = IdleWatchdog(_POLICY, clock)
    for index in range(10):
        call_id = f"call_{index}"
        watchdog.record_tool_call_activity("read_media", {"path": index}, call_id=call_id)
        watchdog.record_tool_result_activity(call_id=call_id)
        watchdog.record_error_activity("Unexpected response type")

    clock.advance(thinking_seconds)

    assert (
        watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE)
        is WatchdogVerdict.CONTINUE
    )


def test_silence_after_a_batch_of_errors_still_ends_at_the_idle_limit() -> None:
    clock = FakeClock()
    watchdog = IdleWatchdog(_POLICY, clock)
    for index in range(10):
        call_id = f"call_{index}"
        watchdog.record_tool_call_activity("read_media", {"path": index}, call_id=call_id)
        watchdog.record_tool_result_activity(call_id=call_id)
        watchdog.record_error_activity("Unexpected response type")

    verdicts: list[WatchdogVerdict] = []
    for _ in range(70):
        clock.advance(5.0)
        verdicts.append(watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE))
        if verdicts[-1] is WatchdogVerdict.FIRE:
            break

    assert verdicts[-1] is WatchdogVerdict.FIRE
    assert watchdog.last_fire_reason is not WatchdogFireReason.REPEATED_ERROR_LOOP
