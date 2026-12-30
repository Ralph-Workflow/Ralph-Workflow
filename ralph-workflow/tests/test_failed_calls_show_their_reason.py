from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.agents.parsers import (
    AgyParser,
    ClaudeInteractiveParser,
    ClaudeParser,
    CodexParser,
    CursorParser,
    OpenCodeParser,
    PiParser,
)
from ralph.agents.parsers.kimi import KimiParser
from ralph.display.activity_model import ActivityProvider
from ralph.display.agent_event_renderer import (
    normalize_event_from_agent_output_line,
    render_event,
)
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_ENV
from ralph.mcp.tools.coordination import InvalidParamsError
from ralph.mcp.tools.names import claude_tool_name_prefix, opencode_tool_name_prefix
from ralph.mcp.tools.workspace import WORKSPACE_READ_CAPABILITY, handle_grep_files
from ralph.workspace.fs import FsWorkspace
from tests.mock_session import MockSession

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.agents.parsers import AgentParser

_OUTSIDE = "/home/dev/.cache/busy-check/log.txt"
_REASON = f"Path '{_OUTSIDE}' resolves outside workspace root"
_CODEX_TEXT = (
    "tool call error: tool call failed for `ralph/read_file`\n\nCaused by:\n"
    f"    Mcp error: -32603: Tool 'read_file' failed: {_REASON}"
)
_SECRET = "hunter2-token"
_NO_REASON = "no reason given"

type Frame = dict[str, object]


def _codex(**item: object) -> Frame:
    call: Frame = {"id": "item_254", "type": "mcp_tool_call", "tool": "read_file"}
    call.update(arguments={"path": _OUTSIDE}, result=None, error=None, status="failed")
    return {"type": "item.completed", "item": {**call, **item}}


def _codex_command(**item: object) -> Frame:
    call: Frame = {"id": "item_19", "type": "command_execution", "command": "make lint"}
    return {"type": "item.completed", "item": {**call, "status": "failed", **item}}


def _agy(**info: object) -> Frame:
    step = {"step_index": 6, "state": "ERROR", "step_type": "tool"}
    return {"event": "step_update", "step_update": {**step, "tool_info": {"name": "x", **info}}}


def _opencode(**state: object) -> Frame:
    call = {"status": "error", "input": {"token": _SECRET}, **state}
    return {"type": "tool_use", "part": {"type": "tool", "tool": "read_file", "state": call}}


def _claude(**block: object) -> Frame:
    result = {"type": "tool_result", "tool_use_id": "t1", "is_error": True, **block}
    return {"type": "user", "message": {"role": "user", "content": [result]}}


def _pi(result: object) -> Frame:
    call: Frame = {"type": "tool_execution_end", "toolCallId": "c1", "toolName": "read_file"}
    return {**call, "isError": True, "args": {"token": _SECRET}, "result": result}


def _cursor(result: object) -> Frame:
    call: Frame = {"mcpToolCall": {"args": {"token": _SECRET}, "result": result}}
    return {"type": "tool_call", "subtype": "completed", "call_id": "c1", "tool_call": call}


def _kimi(**fields: object) -> Frame:
    return {"role": "tool", "tool_call_id": "c1", "is_error": True, **fields}


def _text(value: str) -> list[Frame]:
    return [{"type": "text", "text": value}]


def _shown(parser: AgentParser, frame: Frame, provider: ActivityProvider) -> str:
    lines = list(parser.parse(iter([json.dumps(frame)])))
    failures = [line for line in lines if line.type in {"tool_result", "error"}]
    assert len(failures) == 1, lines
    event = normalize_event_from_agent_output_line(failures[0], provider=provider)
    return render_event(event).plain


_WRAPPED = f"MCP error -32603: Tool 'read_file' failed: {_REASON}"


@pytest.mark.parametrize(
    ("parser", "frame", "provider"),
    [
        (CodexParser, _codex(error={"message": _CODEX_TEXT}), ActivityProvider.CODEX),
        (CodexParser, _codex(error=_CODEX_TEXT), ActivityProvider.CODEX),
        (CodexParser, _codex(result={"content": _text(_WRAPPED)}), ActivityProvider.CODEX),
        (
            CodexParser,
            _codex(type="mcp_tool_result", error={"message": _WRAPPED}),
            ActivityProvider.CODEX,
        ),
        (AgyParser, _agy(error={"type": "TOOL_ERROR", "message": _WRAPPED}), ActivityProvider.AGY),
        (AgyParser, _agy(output=_WRAPPED), ActivityProvider.AGY),
        (OpenCodeParser, _opencode(error=_WRAPPED), ActivityProvider.OPENCODE),
        (OpenCodeParser, _opencode(error={"message": _WRAPPED}), ActivityProvider.OPENCODE),
        (OpenCodeParser, _opencode(output=_WRAPPED), ActivityProvider.OPENCODE),
        (
            ClaudeParser,
            _claude(content=f"<tool_use_error>{_WRAPPED}</tool_use_error>"),
            ActivityProvider.CLAUDE,
        ),
        (ClaudeInteractiveParser, _claude(content=_text(_WRAPPED)), ActivityProvider.CLAUDE),
        (PiParser, _pi({"content": _text(_WRAPPED), "details": {}}), ActivityProvider.PI),
        (PiParser, _pi({"error": {"message": _WRAPPED}}), ActivityProvider.PI),
        (CursorParser, _cursor({"error": {"message": _WRAPPED}}), ActivityProvider.CURSOR),
        (CursorParser, _cursor({"error": _WRAPPED}), ActivityProvider.CURSOR),
        (KimiParser, _kimi(content=_WRAPPED), ActivityProvider.GENERIC),
    ],
)
def test_a_failed_call_shows_the_innermost_reason(
    parser: Callable[[], AgentParser], frame: Frame, provider: ActivityProvider
) -> None:
    shown = _shown(parser(), frame, provider)

    assert "FAIL" in shown
    assert shown.endswith(_REASON)
    for wrapper in ("tool call error", "Caused by", "32603", "' failed:", "tool_use_error"):
        assert wrapper not in shown


@pytest.mark.parametrize(
    ("parser", "frame", "provider"),
    [
        (CodexParser, _codex(), ActivityProvider.CODEX),
        (CodexParser, _codex(result={"content": []}), ActivityProvider.CODEX),
        (CodexParser, _codex_command(), ActivityProvider.CODEX),
        (AgyParser, _agy(), ActivityProvider.AGY),
        (OpenCodeParser, _opencode(), ActivityProvider.OPENCODE),
        (OpenCodeParser, _opencode(error=""), ActivityProvider.OPENCODE),
        (ClaudeParser, _claude(), ActivityProvider.CLAUDE),
        (ClaudeParser, _claude(content=[]), ActivityProvider.CLAUDE),
        (ClaudeInteractiveParser, _claude(content=""), ActivityProvider.CLAUDE),
        (PiParser, _pi({"content": []}), ActivityProvider.PI),
        (PiParser, _pi({"details": {"token": _SECRET}}), ActivityProvider.PI),
        (CursorParser, _cursor({"error": {"token": _SECRET}}), ActivityProvider.CURSOR),
        (KimiParser, _kimi(content=""), ActivityProvider.GENERIC),
    ],
)
def test_a_failed_call_without_a_reason_says_so(
    parser: Callable[[], AgentParser], frame: Frame, provider: ActivityProvider
) -> None:
    shown = _shown(parser(), frame, provider)

    assert "FAIL" in shown
    assert _NO_REASON in shown
    assert _SECRET not in shown


def test_a_failed_codex_command_shows_its_exit_code_and_last_line() -> None:
    output = "Creating environment\nerror: Failed to spawn: `datamodel-codegen`\n"
    frame = _codex_command(aggregated_output=output, exit_code=2)

    shown = _shown(CodexParser(), frame, ActivityProvider.CODEX)

    assert shown.endswith("exit code 2: error: Failed to spawn: `datamodel-codegen`")


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (
            "failed to load command: x\n/g/git.rb:233:in 'check': not checked out (GitError)\n"
            "\tfrom /g/path.rb:99:in 'specs'\n\tfrom /g/spec.rb:27:in 'load'\n",
            "/g/git.rb:233:in 'check': not checked out (GitError)",
        ),
        ("TypeError: x is null\n    at run (/a/b.js:3:14)\n    at /a/c.js:9:1\n", "x is null"),
        ("Exception: boom\n\tat app.Main.run(Main.java:12)\n", "Exception: boom"),
        ("$ lint\n  src/a.py:3: error: bad name\n", "src/a.py:3: error: bad name"),
        ("/src/a.js\n  3:5  error  bad name\n", "3:5  error  bad name"),
        ("stack backtrace:\n   at src/main.rs:3:5\n", "at src/main.rs:3:5"),
        ("  from /g/path.rb:99:in 'specs'\n  from /g/a.rb:2:in 'x'\n", "/g/a.rb:2:in 'x'"),
        ("Error: failed\n  the file is locked\n", "the file is locked"),
    ],
)
def test_a_failed_codex_command_shows_the_error_above_its_stack_frames(
    output: str, expected: str
) -> None:
    frame = _codex_command(aggregated_output=output, exit_code=1)

    assert _shown(CodexParser(), frame, ActivityProvider.CODEX).endswith(expected)


def test_a_message_that_is_only_a_wrapper_is_kept() -> None:
    text = "tool call failed for `ralph/read_file`"

    shown = _shown(CodexParser(), _codex(error={"message": text}), ActivityProvider.CODEX)

    assert shown.endswith(text)


@pytest.mark.parametrize("prefix", ["", claude_tool_name_prefix(), opencode_tool_name_prefix()])
def test_a_path_outside_the_workspace_is_refused_with_a_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, prefix)
    workspace = FsWorkspace(tmp_path / "project")
    next_step = f"folders that {prefix}list_allowed_roots names"

    with pytest.raises(ValueError, match=next_step):
        workspace.read(_OUTSIDE)
    with pytest.raises(InvalidParamsError, match=next_step):
        handle_grep_files(
            MockSession({WORKSPACE_READ_CAPABILITY}), workspace, {"pattern": "x", "path": _OUTSIDE}
        )
