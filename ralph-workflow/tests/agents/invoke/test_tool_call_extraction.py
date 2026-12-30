from __future__ import annotations

import json

from ralph.agents.activity import AgentActivityKind
from ralph.agents.execution_state import strategy_for_transport
from ralph.agents.idle_watchdog.repetition_tracker import RepetitionTracker
from ralph.agents.invoke._tool_call_extraction import (
    extract_tool_call_from_activity_signal,
    extract_tool_call_id_from_activity_signal,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_agy_step_update_tool_name_without_tool_info_yields_unknown_args": (
        "the line carries no arguments, and reporting them as an empty dict made different "
        "calls look identical, so the watchdog stopped healthy sessions; absent arguments are "
        "now reported as None while an explicit empty object stays an empty dict"
    ),
    "test_nanocoder_executed_tool_line_extracts_name_with_multiplication": (
        "the line carries no arguments, and reporting them as an empty dict made different "
        "calls look identical, so the watchdog stopped healthy sessions; absent arguments are "
        "now reported as None while an explicit empty object stays an empty dict"
    ),
    "test_nanocoder_executed_tool_line_extracts_name_without_multiplication": (
        "the line carries no arguments, and reporting them as an empty dict made different "
        "calls look identical, so the watchdog stopped healthy sessions; absent arguments are "
        "now reported as None while an explicit empty object stays an empty dict"
    ),
    "test_nanocoder_executed_tool_line_with_vt_escapes": (
        "the line carries no arguments, and reporting them as an empty dict made different "
        "calls look identical, so the watchdog stopped healthy sessions; absent arguments are "
        "now reported as None while an explicit empty object stays an empty dict"
    ),
}


class TestToolCallExtraction:
    def test_agy_step_update_tool_info_unwraps_name_and_parameters(self) -> None:
        line = json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "conversation_id": "00000000-0000-0000-0000-000000000002",
                    "step_index": 3,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "write_to_file",
                    "tool_info": {
                        "name": "write_to_file",
                        "parameters": {"TargetFile": "/workspace/hello.txt"},
                    },
                },
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "write_to_file"
        assert tool_args == {"TargetFile": "/workspace/hello.txt"}

    def test_agy_step_update_tool_name_without_tool_info_yields_unknown_args(self) -> None:
        line = json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "write_to_file",
                },
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "write_to_file"
        assert tool_args is None

    def test_agy_non_tool_step_update_returns_none(self) -> None:
        line = json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "text_delta": "hello",
                },
            }
        )

        assert extract_tool_call_from_activity_signal(line) is None

    def test_claude_content_block_start_tool_use_unwraps_name_and_input(self) -> None:
        line = json.dumps(
            {
                "type": "content_block_start",
                "content_block": {
                    "type": "tool_use",
                    "name": "Read",
                    "input": {"path": "ralph/display/record_writer.py"},
                },
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "Read"
        assert tool_args == {"path": "ralph/display/record_writer.py"}

    def test_claude_content_block_start_text_block_returns_none(self) -> None:
        line = json.dumps(
            {
                "type": "content_block_start",
                "content_block": {"type": "text", "text": "Claude checks the display."},
            }
        )

        assert extract_tool_call_from_activity_signal(line) is None

    def test_pi_toolcall_end_unwraps_toolcall_name_and_input(self) -> None:
        line = json.dumps(
            {
                "type": "message_update",
                "assistantMessageEvent": {
                    "type": "toolcall_end",
                    "contentIndex": 1,
                    "toolCall": {
                        "id": "call-1",
                        "name": "Read",
                        "input": {"path": "ralph/display/record_writer.py"},
                    },
                },
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "Read"
        assert tool_args == {"path": "ralph/display/record_writer.py"}

    def test_non_tool_json_line_returns_none(self) -> None:
        line = json.dumps({"type": "assistant", "message": {"content": []}})

        assert extract_tool_call_from_activity_signal(line) is None

    def test_pi_strategy_classifies_toolcall_end_as_tool_use(self) -> None:
        line = json.dumps(
            {
                "type": "message_update",
                "assistantMessageEvent": {
                    "type": "toolcall_end",
                    "contentIndex": 1,
                    "toolCall": {
                        "id": "call-1",
                        "name": "Read",
                        "input": {"path": "ralph/display/record_writer.py"},
                    },
                },
            }
        )

        signal = strategy_for_transport(AgentTransport.PI).classify_activity_line(line)

        assert signal is not None
        assert signal.kind == AgentActivityKind.TOOL_USE
        assert signal.raw == line

    def test_codex_item_completed_mcp_tool_call_extracts_name_and_arguments(self) -> None:
        line = json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "id": "mcp-1",
                    "type": "mcp_tool_call",
                    "tool": "list_mcp_resources",
                    "arguments": {"server": "ralph"},
                    "status": "completed",
                    "result": {"content": [{"type": "text", "text": '{"resources":[]}'}]},
                },
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "list_mcp_resources"
        assert tool_args == {"server": "ralph"}

    def test_codex_item_started_mcp_tool_call_extracts_name_and_arguments(self) -> None:
        line = json.dumps(
            {
                "type": "item.started",
                "item": {
                    "id": "mcp-1",
                    "type": "mcp_tool_call",
                    "tool": "list_mcp_resources",
                    "arguments": {"server": "ralph"},
                    "status": "in_progress",
                },
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "list_mcp_resources"
        assert tool_args == {"server": "ralph"}

    def test_codex_item_command_execution_extracts_bash_and_command(self) -> None:
        line = json.dumps(
            {
                "type": "item.started",
                "item": {
                    "id": "cmd-1",
                    "type": "command_execution",
                    "command": "uv run pytest -q",
                    "status": "in_progress",
                },
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "bash"
        assert tool_args == {"command": "uv run pytest -q"}

    def test_gemini_sse_data_tool_call_extracts_name_and_args(self) -> None:
        line = 'data: {"type":"tool_call","name":"Read","args":{"path":"ralph/display/record_writer.py"}}'

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "Read"
        assert tool_args == {"path": "ralph/display/record_writer.py"}

    def test_gemini_function_call_frame_extracts_name_and_args(self) -> None:
        line = json.dumps(
            {
                "type": "function_call",
                "name": "bash",
                "args": {"command": "ls -la"},
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "bash"
        assert tool_args == {"command": "ls -la"}

    def test_gemini_nested_function_call_dict_extracts_name_and_args(self) -> None:
        line = json.dumps(
            {
                "function_call": {
                    "name": "read_file",
                    "args": {"path": "foo.py"},
                }
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "read_file"
        assert tool_args == {"path": "foo.py"}

    def test_gemini_parts_function_call_extracts_name_and_args(self) -> None:
        line = json.dumps(
            {
                "parts": [
                    {
                        "function_call": {
                            "name": "view_file",
                            "args": {"target": "bar.txt"},
                        }
                    }
                ]
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "view_file"
        assert tool_args == {"target": "bar.txt"}

    def test_gemini_candidates_function_call_extracts_name_and_args(self) -> None:
        line = json.dumps(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "function_call": {
                                        "name": "read_file",
                                        "args": {"path": "foo.py"},
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        )

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "read_file"
        assert tool_args == {"path": "foo.py"}

    def test_codex_wrapper_item_without_arguments_yields_unknown_args(self) -> None:
        line = json.dumps(
            {
                "type": "item.started",
                "item": {"id": "item_106", "type": "tool_call", "tool": "exec"},
            }
        )

        assert extract_tool_call_from_activity_signal(line) == ("exec", None)

    def test_a_call_that_reports_empty_arguments_yields_known_empty_args(self) -> None:
        line = json.dumps(
            {
                "type": "item.started",
                "item": {
                    "id": "item_7",
                    "type": "mcp_tool_call",
                    "tool": "list_allowed_roots",
                    "arguments": {},
                },
            }
        )

        assert extract_tool_call_from_activity_signal(line) == ("list_allowed_roots", {})

    def test_nanocoder_executed_tool_line_extracts_name_with_multiplication(self) -> None:
        line = "⚒ Executed Read \u00d7 1"

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "Read"
        assert tool_args is None

    def test_nanocoder_executed_tool_line_extracts_name_without_multiplication(self) -> None:
        line = "⚒ Executed write_file"

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "write_file"
        assert tool_args is None

    def test_nanocoder_executed_tool_line_with_vt_escapes(self) -> None:
        line = "\x1b[2K\r⚒ Executed list_dir \u00d7 3\n"

        result = extract_tool_call_from_activity_signal(line)

        assert result is not None
        tool_name, tool_args = result
        assert tool_name == "list_dir"
        assert tool_args is None


def _agy_subagent_dispatch(step_index: int, role: str, prompt: str) -> str:
    return json.dumps(
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": "f60d560b",
                "step_index": step_index,
                "state": "ACTIVE",
                "step_type": "subagent",
                "tool_name": "invoke_subagent",
                "subagent_info": {
                    "subagents": [{"type_name": "general", "role": role, "initial_prompt": prompt}]
                },
            },
        }
    )


def test_agy_subagent_dispatch_carries_its_subagent_brief_as_arguments() -> None:
    result = extract_tool_call_from_activity_signal(
        _agy_subagent_dispatch(55, "Unit U1 Implementer", "Delete the script registry")
    )

    assert result is not None
    tool_name, tool_args = result
    assert tool_name == "invoke_subagent"
    assert "Unit U1 Implementer" in json.dumps(tool_args)
    assert "Delete the script registry" in json.dumps(tool_args)


def _tracker_after(calls: list[tuple[str, dict[str, object]]]) -> RepetitionTracker:
    tracker = RepetitionTracker(
        FakeClock(start=0.0),
        consecutive_threshold=5,
        window_count=8,
        window_seconds=600.0,
    )
    for tool_name, tool_args in calls:
        tracker.mark_tool_call(tool_name, tool_args)
    return tracker


def test_fanning_out_distinct_agy_subagents_is_not_a_repeated_tool_call() -> None:
    calls = [
        extract_tool_call_from_activity_signal(
            _agy_subagent_dispatch(54 + index, f"Unit U{index} Implementer", f"work unit {index}")
        )
        for index in range(1, 9)
    ]

    assert all(call is not None for call in calls)
    assert _tracker_after([call for call in calls if call is not None]).tripped() is False


def test_dispatching_the_same_agy_subagent_brief_repeatedly_still_trips() -> None:
    call = extract_tool_call_from_activity_signal(
        _agy_subagent_dispatch(54, "Unit U1 Implementer", "Delete the script registry")
    )

    assert call is not None
    assert _tracker_after([call] * 8).tripped() is True


def test_extract_tool_call_id_across_pi_claude_codex_and_opencode() -> None:
    pi_toolcall_end = json.dumps(
        {
            "type": "message_update",
            "assistantMessageEvent": {
                "type": "toolcall_end",
                "contentIndex": 0,
                "toolCall": {"id": "call_pi_1", "name": "bash", "arguments": {"command": "ls"}},
            },
        }
    )
    pi_exec_start = json.dumps(
        {
            "type": "tool_execution_start",
            "toolCallId": "call_pi_1",
            "toolName": "bash",
            "args": {"command": "ls"},
        }
    )
    claude_tool_use = json.dumps(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"path": "a.py"}}
                ]
            },
        }
    )
    codex_item = json.dumps(
        {
            "type": "item.started",
            "item": {"id": "item_1", "type": "command_execution", "command": "pytest"},
        }
    )
    opencode_tool = json.dumps(
        {
            "type": "tool_use",
            "part": {"type": "tool", "callID": "call_oc_1", "tool": "bash", "input": {}},
        }
    )

    assert extract_tool_call_id_from_activity_signal(pi_toolcall_end) == "call_pi_1"
    assert extract_tool_call_id_from_activity_signal(pi_exec_start) == "call_pi_1"
    assert extract_tool_call_id_from_activity_signal(claude_tool_use) == "toolu_1"
    assert extract_tool_call_id_from_activity_signal(codex_item) == "item_1"
    assert extract_tool_call_id_from_activity_signal(opencode_tool) == "call_oc_1"
