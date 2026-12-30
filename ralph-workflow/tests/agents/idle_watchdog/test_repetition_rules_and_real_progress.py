from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import AgentExecutionState, strategy_for_transport
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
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
from ralph.process.child_liveness import AliveBy

if TYPE_CHECKING:
    from ralph.agents.idle_watchdog import WaitingCorroborator

_EVIDENCE_TTL_SECONDS = 30.0


class _LiveChildMonitor:
    def __init__(self, live: int) -> None:
        self._live = live

    def live_subagent_count(self) -> int:
        return self._live

    def spawned_subagent_count(self) -> int:
        return self._live

    def discover_subagent_outputs(self) -> dict[str, object]:
        return {}


def _watchdog(
    clock: FakeClock,
    *,
    max_session_seconds: float | None = None,
    live_children: int = 0,
    corroborator: WaitingCorroborator | None = None,
) -> IdleWatchdog:
    return IdleWatchdog(
        TimeoutPolicy(
            idle_timeout_seconds=300.0,
            drain_window_seconds=0.0,
            max_session_seconds=max_session_seconds,
            repeated_error_consecutive_threshold=5,
            repeated_error_window_count=8,
            repeated_error_window_seconds=600.0,
            activity_evidence_ttl_seconds=_EVIDENCE_TTL_SECONDS,
            post_tool_result_progression_seconds=None,
        ),
        clock,
        process_monitor=_LiveChildMonitor(live_children),
        corroborator=corroborator,
    )


def _evaluate(watchdog: IdleWatchdog) -> WatchdogVerdict:
    return watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE)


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


def _read_all(transport: AgentTransport, lines: list[str]) -> list[str]:
    ctx = ProcessReaderCtx(
        config=AgentConfig(cmd="agent", transport=transport),
        policy=TimeoutPolicy(idle_timeout_seconds=300.0, repeated_error_consecutive_threshold=5),
        execution_strategy=strategy_for_transport(transport),
        liveness_probe=None,
        waiting_listener=None,
        monitor=None,
        workspace_path=None,
    )
    return list(ProcessLineReader(_EndedProcess(lines), ctx, FakeClock()).read_lines())


def _codex_wrapper_line(event: str, index: int) -> str:
    return json.dumps(
        {"type": event, "item": {"id": f"item_{index}", "type": "tool_call", "tool": "exec"}}
    )


def _opencode_invalid_call_line(index: int) -> str:
    error = "Invalid input for tool ralph_exec: JSON parsing failed"
    return json.dumps(
        {
            "type": "tool_use",
            "sessionID": "ses_1",
            "part": {
                "type": "tool",
                "tool": "invalid",
                "callID": f"call_{index}",
                "state": {
                    "status": "completed",
                    "input": {"tool": "ralph_exec", "error": error},
                    "output": error,
                },
            },
        }
    )


def test_codex_wrapper_calls_without_arguments_do_not_fire() -> None:
    lines = [
        _codex_wrapper_line(event, index)
        for index in range(12)
        for event in ("item.started", "item.completed")
    ]

    assert _read_all(AgentTransport.CODEX, lines) == lines


def test_an_endless_loop_of_calls_without_arguments_ends_at_the_session_ceiling() -> None:
    clock = FakeClock()
    watchdog = _watchdog(clock, max_session_seconds=400.0)

    for index in range(399):
        watchdog.record_tool_call_activity("exec", None, call_id=f"item_{index}")
        watchdog.record_tool_use_activity()
        clock.advance(1.0)
        assert _evaluate(watchdog) == WatchdogVerdict.CONTINUE
    clock.advance(1.0)

    assert _evaluate(watchdog) == WatchdogVerdict.FIRE
    assert watchdog.last_fire_reason == WatchdogFireReason.SESSION_CEILING_EXCEEDED


def test_opencode_invalid_call_loop_is_stopped() -> None:
    lines = [_opencode_invalid_call_line(index) for index in range(5)]

    with pytest.raises(IdleStreamTimeoutError, match="repeated the same invalid tool call"):
        _read_all(AgentTransport.OPENCODE, lines)


def test_identical_calls_fire_while_each_is_also_reported_as_subagent_work() -> None:
    clock = FakeClock()
    watchdog = _watchdog(clock)

    for index in range(5):
        watchdog.record_tool_call_activity("invalid", {"tool": "exec"}, call_id=f"call_{index}")
        watchdog.record_subagent_work(description="tool_use:invalid")
        clock.advance(4.0)

    assert _evaluate(watchdog) == WatchdogVerdict.FIRE
    assert watchdog.last_fire_reason == WatchdogFireReason.REPEATED_IDENTICAL_TOOL_CALL


def test_identical_calls_through_ralph_tools_fire_while_calls_keep_arriving() -> None:
    clock = FakeClock()
    watchdog = _watchdog(clock)

    for index in range(5):
        watchdog.record_tool_call_activity("exec", {"command": "ls"}, call_id=f"call_{index}")
        watchdog.record_mcp_tool_call(tool_name="exec")
        clock.advance(1.0)

    assert _evaluate(watchdog) == WatchdogVerdict.FIRE
    assert watchdog.last_fire_reason == WatchdogFireReason.REPEATED_IDENTICAL_TOOL_CALL


@pytest.mark.parametrize(
    ("live_children", "alive_by"),
    [(1, None), (0, AliveBy.FRESH_PROGRESS), (0, AliveBy.FRESH_HEARTBEAT_ONLY)],
)
def test_a_lead_polling_while_a_child_works_is_not_stopped(
    live_children: int, alive_by: AliveBy | None
) -> None:
    clock = FakeClock()
    watchdog = _watchdog(
        clock,
        live_children=live_children,
        corroborator=lambda: CorroborationSnapshot(alive_by=alive_by),
    )

    for index in range(8):
        watchdog.record_tool_call_activity("job_status", {"id": "a"}, call_id=f"call_{index}")
        watchdog.record_subagent_work(description="child is reading files")
        clock.advance(4.0)

    assert _evaluate(watchdog) == WatchdogVerdict.CONTINUE


def test_an_error_burst_does_not_stop_an_agent_that_moved_on() -> None:
    clock = FakeClock()
    watchdog = _watchdog(clock)
    for _ in range(10):
        watchdog.record_error_activity("MCP error -32001: Request timed out")
        clock.advance(1.0)
    for index in range(20):
        watchdog.record_tool_call_activity("read_file", {"path": f"src/module_{index}.py"})
        watchdog.record_tool_result_activity()
        clock.advance(1.0)

    clock.advance(_EVIDENCE_TTL_SECONDS)

    assert _evaluate(watchdog) == WatchdogVerdict.CONTINUE


def _claude_line(parent: str | None, block: dict[str, object]) -> str:
    return json.dumps(
        {
            "type": "user" if block["type"] == "tool_result" else "assistant",
            "parent_tool_use_id": parent,
            "message": {"content": [block]},
        }
    )


@pytest.mark.parametrize(("parent", "observed"), [(None, False), ("toolu_parent", True)])
def test_only_claude_lines_from_a_child_agent_count_as_subagent_work(
    parent: str | None, observed: bool
) -> None:
    lines = [
        _claude_line(parent, {"type": "text", "text": "reading"}),
        _claude_line(None, {"type": "tool_result", "tool_use_id": "toolu_parent"}),
        *(
            _claude_line(
                None, {"type": "tool_use", "id": f"t{index}", "name": "Read", "input": {"p": "a"}}
            )
            for index in range(5)
        ),
    ]

    with pytest.raises(IdleStreamTimeoutError) as stopped:
        _read_all(AgentTransport.CLAUDE, lines)

    assert stopped.value.facts.subagent_activity_observed is observed
