from __future__ import annotations

import json

from ralph.agents.activity import AgentActivityKind
from ralph.agents.execution_state import AgentExecutionState, strategy_for_transport
from ralph.agents.execution_state.generic_execution_strategy import GenericExecutionStrategy
from ralph.agents.idle_watchdog import IdleWatchdog, TimeoutPolicy, WatchdogVerdict
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport


def _pi_tool_execution_update(
    tool_name: str,
    args: dict[str, object],
    *,
    call_id: str,
    partial_text: str,
) -> str:
    return json.dumps(
        {
            "type": "tool_execution_update",
            "toolCallId": call_id,
            "toolName": tool_name,
            "args": args,
            "partialResult": {"content": [{"type": "text", "text": partial_text}]},
        }
    )


def test_pi_tool_execution_update_is_classified_as_stream_delta_not_tool_use() -> None:
    pi_strategy = strategy_for_transport(AgentTransport.PI)
    generic_strategy = GenericExecutionStrategy()
    subagent_wait_update = _pi_tool_execution_update(
        "subagent_wait",
        {"all": True, "timeoutMs": 60000},
        call_id="call_1f9cc07bd2cb4cf393a32815",
        partial_text="Waiting 29.4s for 6 async run(s).",
    )
    bash_update = _pi_tool_execution_update(
        "bash",
        {"command": "make test"},
        call_id="call_bash_1",
        partial_text="running tests...",
    )

    for strategy in (pi_strategy, generic_strategy):
        for line in (subagent_wait_update, bash_update):
            signal = strategy.classify_activity_line(line)
            assert signal is not None
            assert signal.kind == AgentActivityKind.STREAM_DELTA


def test_codex_item_updated_tool_is_classified_as_stream_delta_not_tool_use() -> None:
    generic_strategy = GenericExecutionStrategy()
    line = json.dumps(
        {
            "type": "item.updated",
            "item": {
                "id": "cmd-1",
                "type": "command_execution",
                "command": "make test",
                "status": "in_progress",
            },
        }
    )

    signal = generic_strategy.classify_activity_line(line)

    assert signal is not None
    assert signal.kind == AgentActivityKind.STREAM_DELTA


def test_pi_single_tool_call_with_thirty_streaming_updates_never_fires_watchdog() -> None:
    clock = FakeClock()
    watchdog = IdleWatchdog(
        clock=clock,
        config=TimeoutPolicy(
            idle_timeout_seconds=60.0,
            repeated_error_consecutive_threshold=5,
            repeated_error_window_count=8,
            repeated_error_window_seconds=600.0,
        ),
    )
    strategy = strategy_for_transport(AgentTransport.PI)
    tool_call_id = "call_1f9cc07bd2cb4cf393a32815"
    tool_name = "bash"
    tool_args: dict[str, object] = {"command": "pytest -q"}

    frames = [
        json.dumps(
            {
                "type": "message_update",
                "assistantMessageEvent": {
                    "type": "toolcall_end",
                    "contentIndex": 0,
                    "toolCall": {"id": tool_call_id, "name": tool_name, "arguments": tool_args},
                },
            }
        ),
        json.dumps(
            {
                "type": "tool_execution_start",
                "toolCallId": tool_call_id,
                "toolName": tool_name,
                "args": tool_args,
            }
        ),
        *[
            _pi_tool_execution_update(
                tool_name,
                tool_args,
                call_id=tool_call_id,
                partial_text=f"running step {idx}",
            )
            for idx in range(30)
        ],
    ]

    for frame in frames:
        signal = strategy.classify_activity_line(frame)
        assert signal is not None
        if signal.kind == AgentActivityKind.TOOL_USE:
            watchdog.record_tool_call_activity(tool_name, tool_args, call_id=tool_call_id)
            watchdog.record_tool_use_activity()
        else:
            watchdog.record_activity()
        clock.advance(1.0)
        verdict = watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE)
        assert verdict == WatchdogVerdict.CONTINUE
