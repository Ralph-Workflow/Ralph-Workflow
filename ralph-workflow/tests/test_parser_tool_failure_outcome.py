from __future__ import annotations

import json
import re
from io import StringIO
from typing import TYPE_CHECKING

import pytest
from rich.console import Console

from ralph.agents.parsers import AgentOutputLine, AgyParser, CodexParser
from ralph.agents.parsers.opencode import OpenCodeParser
from ralph.display.activity_model import ActivityProvider
from ralph.display.agent_event_renderer import (
    normalize_event_from_agent_output_line,
    render_event,
)
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.display.record_writer import rendered_record_path
from ralph.pipeline.activity_stream import stream_parsed_agent_activity

if TYPE_CHECKING:
    from pathlib import Path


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


def _job_reply(*, running: bool, output: str = "") -> str:
    return json.dumps(
        {
            "job_id": "job_8qiwqUSnRvs8O_T5",
            "running": running,
            "elapsed_s": 45.0033,
            "remaining_s": 3555,
            "output": {"stdout": output, "stderr": "", "truncated": False},
            "verdict": None,
            "instruction": "Call exec_wait with this job_id.",
            "unpolled_limit": "The job is stopped when nobody asks for it.",
        }
    )


def _codex_frames(tool: str, text: str) -> list[dict[str, object]]:
    item = {"id": "i1", **_mcp_call(text, "completed"), "tool": tool}
    return [{"type": "item.completed", "item": item}]


def _agy_frames(tool: str, text: str) -> list[dict[str, object]]:
    call = {"Arguments": {"command": "bin/ci"}, "ServerName": "ralph", "ToolName": tool}
    info = {"name": "call_mcp_tool", "parameters": call, "output": text}
    step = {
        "step_index": 26,
        "state": "DONE",
        "step_type": "tool",
        "tool_name": "call_mcp_tool",
        "tool_info": info,
    }
    return [{"event": "step_update", "step_update": step}]


def _opencode_frames(tool: str, text: str) -> list[dict[str, object]]:
    state = {"status": "completed", "input": {"command": "bin/ci"}, "output": text}
    part = {"type": "tool", "tool": f"ralph_{tool}", "callID": "call_1", "state": state}
    return [{"type": "tool_use", "part": part}]


def _pi_frames(tool: str, text: str) -> list[dict[str, object]]:
    result = {"content": [{"type": "text", "text": text}]}
    call = {"toolCallId": "call_1", "toolName": f"mcp__ralph__{tool}", "isError": False}
    return [{"type": "tool_execution_end", **call, "result": result}]


def _claude_call(tool: str, call_id: str) -> dict[str, object]:
    call = {"type": "tool_use", "id": call_id, "name": f"mcp__ralph__{tool}", "input": {}}
    return {"type": "assistant", "message": {"role": "assistant", "content": [call]}}


def _claude_result(call_id: str, content: object) -> dict[str, object]:
    result = {"type": "tool_result", "tool_use_id": call_id, "content": content}
    return {"type": "user", "message": {"role": "user", "content": [result]}}


def _claude_frames(tool: str, text: str) -> list[dict[str, object]]:
    return [
        _claude_call(tool, "toolu_1"),
        _claude_call("grep_files", "toolu_2"),
        _claude_result("toolu_1", [{"type": "text", "text": text}]),
    ]


def _claude_frames_with_plain_text(tool: str, text: str) -> list[dict[str, object]]:
    return [_claude_call(tool, "toolu_1"), _claude_result("toolu_1", text)]


_NOTE = "\nNote: exec has no such argument and ignored max_output_chars."

_FRAMES = {
    "codex": _codex_frames,
    "agy": _agy_frames,
    "opencode": _opencode_frames,
    "pi": _pi_frames,
    "claude": _claude_frames,
    "claude_interactive": _claude_frames_with_plain_text,
}


def _pane_and_transcript(
    tmp_path: Path, agent: str, frames: list[dict[str, object]]
) -> tuple[tuple[str, str], str]:
    buffer = StringIO()
    console = Console(file=buffer, force_terminal=False, color_system=None, width=2000)
    display = ParallelDisplay(
        make_display_context(console=console, env={"CI": "1"}), workspace_root=tmp_path
    )
    rendered: list[str] = []
    stream_parsed_agent_activity(
        [json.dumps(frame) for frame in frames],
        agent,
        agent,
        display,
        rendered_output_sink=rendered,
    )
    shown = [line for line in buffer.getvalue().splitlines() if "[result]" in line]
    display.stop()
    transcript = rendered_record_path(tmp_path, agent).read_text(encoding="utf-8")
    return ("\n".join(shown), rendered[-1]), transcript.splitlines()[-1]


@pytest.mark.parametrize("agent", _FRAMES)
@pytest.mark.parametrize("tool", ["exec", "exec_wait", "unsafe_exec"])
@pytest.mark.parametrize("note", ["", _NOTE], ids=["reply", "reply with a note"])
def test_a_job_that_is_still_running_is_shown_as_running(
    tmp_path: Path, agent: str, tool: str, note: str
) -> None:
    frames = _FRAMES[agent](tool, _job_reply(running=True) + note)

    pane, transcript = _pane_and_transcript(tmp_path, agent, frames)

    assert re.search(r"\brunning \{", transcript)
    assert not re.search(r"\bok \{", transcript)
    for line in pane:
        assert "still running after 45 s (job_8qiwqUSnRvs8O_T5)" in line
        assert "◐ RUN" in line
        assert "PASS" not in line
        assert "FAIL" not in line


@pytest.mark.parametrize("agent", _FRAMES)
@pytest.mark.parametrize(
    ("tool", "text"),
    [
        ("exec_wait", _job_reply(running=False, output='{"job_id": "job_1", "running": true}')),
        ("exec", f"Command: cat reply.json\nExit code: 0\n{_job_reply(running=True)}"),
        ("exec", '{"format": "summary", "returncode": 0, "stdout": "\\"running\\": true"}'),
        ("read_file", _job_reply(running=True)),
    ],
    ids=["finished job", "printed by the command", "summary", "read from a file"],
)
def test_only_the_reply_about_a_running_job_is_shown_as_running(
    tmp_path: Path, agent: str, tool: str, text: str
) -> None:
    pane, transcript = _pane_and_transcript(tmp_path, agent, _FRAMES[agent](tool, text))

    assert re.search(r"\bok\b", transcript)
    for line in pane:
        assert "✓ PASS" in line
        assert "still running" not in line


def test_a_claude_result_without_a_known_call_is_not_guessed_from_its_text(tmp_path: Path) -> None:
    frames = [_claude_call("exec", "toolu_1"), _claude_result("toolu_9", _job_reply(running=True))]

    pane, transcript = _pane_and_transcript(tmp_path, "claude", frames)

    assert re.search(r"\bok\b", transcript)
    assert all("still running" not in line for line in pane)
