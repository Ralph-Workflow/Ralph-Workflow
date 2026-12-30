from __future__ import annotations

import json

import pytest

from ralph.agents.parsers import get_parser
from ralph.display.activity_event_kind import ActivityEventKind
from ralph.display.activity_model import EventOptions, make_event
from ralph.display.activity_provider import ActivityProvider
from ralph.display.agent_event_renderer import render_event_kind_text
from ralph.display.presented_entry import build_presented_entry

_ROLE = "Census Verifier"


def _dispatch_step(state: str, **extra: object) -> dict[str, object]:
    return {
        "event": "step_update",
        "step_update": {
            "conversation_id": "lead",
            "step_index": 4,
            "state": state,
            "step_type": "subagent",
            "tool_name": "invoke_subagent",
            "subagent_info": {"subagents": [{"role": _ROLE, "conversation_id": "child"}]},
            **extra,
        },
    }


def _claude_result(**extra: object) -> dict[str, object]:
    result = {
        "type": "tool_result",
        "tool_use_id": "t1",
        "content": [{"type": "text", "text": "Async agent launched successfully."}],
    }
    return {"type": "user", "message": {"role": "user", "content": [result]}, **extra}


def _opencode_task(state: str, *, background: bool) -> dict[str, object]:
    return {
        "type": "tool_use",
        "part": {
            "type": "tool",
            "tool": "task",
            "callID": "c1",
            "state": {
                "status": "completed",
                "input": {"description": "Look"},
                "output": f'<task id="ses_1" state="{state}">\nreport\n</task>',
                "metadata": {"background": background},
            },
        },
    }


def _pi_subagent(details: dict[str, object]) -> dict[str, object]:
    return {
        "type": "tool_execution_end",
        "toolCallId": "p1",
        "toolName": "subagent",
        "result": {"content": [{"type": "text", "text": "Async: small"}], "details": details},
        "isError": False,
    }


_LAUNCHES = [
    pytest.param("agy", _dispatch_step("DONE", duration_seconds=1.33), id="antigravity"),
    pytest.param(
        "claude", _claude_result(tool_use_result={"status": "async_launched"}), id="claude"
    ),
    pytest.param(
        "claude_interactive",
        _claude_result(toolUseResult={"isAsync": True, "status": "async_launched"}),
        id="claude-interactive",
    ),
    pytest.param("opencode", _opencode_task("running", background=True), id="opencode"),
    pytest.param("pi", _pi_subagent({"asyncId": "run-1"}), id="pi"),
]
_ENDS = [
    pytest.param("claude", _claude_result(tool_use_result={"status": "completed"}), id="claude"),
    pytest.param(
        "claude_interactive",
        _claude_result(toolUseResult={"status": "completed"}),
        id="claude-interactive",
    ),
    pytest.param("opencode", _opencode_task("completed", background=False), id="opencode"),
    pytest.param("pi", _pi_subagent({"mode": "single", "results": []}), id="pi"),
]


def _shown(parser_key: str, *frames: dict[str, object]) -> list[tuple[str, str]]:
    shown: list[tuple[str, str]] = []
    for line in get_parser(parser_key).parse(iter(json.dumps(frame) for frame in frames)):
        if line.type not in {"tool_result", "error"}:
            continue
        kind = ActivityEventKind(line.type)
        event = make_event(
            provider=ActivityProvider.GENERIC,
            kind=kind,
            options=EventOptions(content=line.content, metadata=line.metadata, source="unit"),
        )
        shown.append(
            (
                render_event_kind_text(kind, line.content, metadata=line.metadata),
                build_presented_entry(event, unit_id="unit").body,
            )
        )
    return shown


@pytest.mark.parametrize(("parser_key", "frame"), _LAUNCHES)
def test_a_launch_is_shown_as_a_launch(parser_key: str, frame: dict[str, object]) -> None:
    [(live, recorded)] = _shown(parser_key, frame)

    assert "PASS" not in live
    assert "INFO" in live
    assert "launched" in recorded.split()
    assert "ok" not in recorded.split()


@pytest.mark.parametrize(("parser_key", "frame"), _ENDS)
def test_a_finished_subagent_is_still_shown_as_passed(
    parser_key: str, frame: dict[str, object]
) -> None:
    [(live, recorded)] = _shown(parser_key, frame)

    assert "PASS" in live
    assert "ok" in recorded.split()


def test_the_time_taken_to_launch_is_not_shown_as_the_subagents_duration() -> None:
    [(live, _recorded)] = _shown(
        "agy", _dispatch_step("ACTIVE"), _dispatch_step("DONE", duration_seconds=1.33)
    )

    assert _ROLE in live
    assert "launched" in live
    assert "1.33" not in live


def test_a_launch_that_failed_is_shown_as_failed() -> None:
    [(live, recorded)] = _shown("agy", _dispatch_step("ERROR"))

    assert "FAIL" in live
    assert "failed" in recorded.split()
    assert "launched" not in live
