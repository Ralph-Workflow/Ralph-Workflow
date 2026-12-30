from __future__ import annotations

import json

import pytest

from ralph.agents.parsers import AgentOutputLine, AgyParser, CodexParser
from ralph.agents.parsers.opencode import OpenCodeParser
from ralph.display.activity_model import ActivityProvider
from ralph.display.agent_event_renderer import (
    normalize_event_from_agent_output_line,
    render_event,
)


def _rendered_result(lines: list[AgentOutputLine], provider: ActivityProvider) -> str:
    results = [line for line in lines if line.type == "tool_result"]
    assert len(results) == 1, lines
    event = normalize_event_from_agent_output_line(results[0], provider=provider)
    return render_event(event).plain


@pytest.mark.parametrize(("tool", "outcome"), [("invalid", "FAIL"), ("bash", "PASS")])
def test_opencode_argument_rejection_is_distinct_from_printing_an_error(
    tool: str, outcome: str
) -> None:
    error = "Invalid input for tool ralph_exec: JSON parsing failed"
    state = {
        "status": "completed",
        "input": {"tool": "ralph_exec", "error": error}
        if tool == "invalid"
        else {"command": "cat"},
        "output": error,
    }
    frame = {"type": "tool_use", "part": {"type": "tool", "tool": tool, "state": state}}
    lines = list(OpenCodeParser().parse(iter([json.dumps(frame)])))
    event = normalize_event_from_agent_output_line(lines[-1], provider=ActivityProvider.OPENCODE)
    rendered = render_event(event).plain
    assert outcome in rendered
    assert "JSON parsing failed" in rendered


def test_a_call_opencode_rejected_is_named_after_the_tool_the_agent_called() -> None:
    error = "Invalid input for tool ralph_exec: JSON parsing failed"
    state = {
        "status": "completed",
        "input": {"tool": "ralph_exec", "error": error},
        "output": f"The arguments provided to the tool are invalid: {error}",
    }
    part = {"type": "tool", "tool": "invalid", "callID": "call_1", "state": state}
    lines = list(OpenCodeParser().parse(iter([json.dumps({"type": "tool_use", "part": part})])))

    assert [(line.type, line.metadata["tool"]) for line in lines] == [
        ("tool_use", "exec"),
        ("error", "exec"),
    ]
    assert lines[-1].content == error


def _codex_result(item: dict[str, object]) -> str:
    completed: dict[str, object] = {"id": "item_124", **item}
    frame: dict[str, object] = {"type": "item.completed", "item": completed}
    lines = list(CodexParser().parse(iter([json.dumps(frame)])))
    return _rendered_result(lines, ActivityProvider.CODEX)


def _mcp_call(text: str, status: str) -> dict[str, object]:
    return {
        "type": "mcp_tool_call",
        "server": "ralph",
        "tool": "exec",
        "arguments": {"command": "tools/full-check.sh"},
        "result": {"content": [{"type": "text", "text": text}], "structured_content": None},
        "error": None,
        "status": status,
    }


def test_a_failed_codex_mcp_call_with_a_null_error_renders_as_fail() -> None:
    rendered = _codex_result(_mcp_call("Running job limit exceeded (max 4)", "failed"))

    assert "FAIL" in rendered
    assert "PASS" not in rendered
    assert "Running job limit exceeded" in rendered


def test_a_completed_codex_mcp_call_renders_as_pass() -> None:
    rendered = _codex_result(_mcp_call("Exit code: 0", "completed"))

    assert "PASS" in rendered
    assert "FAIL" not in rendered


@pytest.mark.parametrize(
    "item",
    [
        {"type": "command_execution", "command": "make verify", "exit_code": None},
        {"type": "mcp_tool_result", "tool": "exec", "result": "refused"},
    ],
)
@pytest.mark.parametrize(("status", "badge"), [("failed", "FAIL"), ("completed", "PASS")])
def test_every_codex_result_item_reports_its_status(
    item: dict[str, object], status: str, badge: str
) -> None:
    assert badge in _codex_result({**item, "status": status})


def _agy_step(state: str, **info: object) -> str:
    tool_info: dict[str, object] = {"name": "exec", **info}
    step: dict[str, object] = {
        "step_index": 6,
        "state": state,
        "step_type": "tool",
        "tool_info": tool_info,
    }
    frame: dict[str, object] = {"event": "step_update", "step_update": step}
    return json.dumps(frame)


_AGY_ERROR = _agy_step("ERROR", error={"type": "TOOL_ERROR", "message": "unknown tool: exec"})


@pytest.mark.parametrize("frames", [[_agy_step("ACTIVE"), _AGY_ERROR], [_AGY_ERROR]])
def test_a_failed_agy_tool_call_renders_its_error_as_fail(frames: list[str]) -> None:
    lines = list(AgyParser().parse(iter(frames)))

    rendered = _rendered_result(lines, ActivityProvider.AGY)

    assert [line.type for line in lines] == ["tool_use", "tool_result"]
    assert "FAIL" in rendered
    assert "unknown tool: exec" in rendered


def test_a_finished_agy_tool_call_renders_as_pass() -> None:
    lines = list(AgyParser().parse(iter([_agy_step("DONE", output="ok")])))

    assert "PASS" in _rendered_result(lines, ActivityProvider.AGY)
