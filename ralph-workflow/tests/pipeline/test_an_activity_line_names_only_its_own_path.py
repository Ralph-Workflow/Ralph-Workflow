from __future__ import annotations

import json
from io import StringIO
from typing import TYPE_CHECKING

import pytest
from rich.console import Console

from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline.activity_stream import stream_parsed_agent_activity
from ralph.pipeline.state import PipelineState

if TYPE_CHECKING:
    from pathlib import Path

_HANDLE = "ralph://media/054e497f"


def _codex(event: str, item_id: str, item_type: str, tool: str, **fields: object) -> str:
    item = {"id": item_id, "type": item_type, "tool": tool, **fields}
    return json.dumps({"type": event, "item": item})


def _call(item_id: str, tool: str, **arguments: object) -> str:
    return _codex("item.started", item_id, "mcp_tool_call", tool, arguments=arguments)


def _result(item_id: str, tool: str, **arguments: object) -> str:
    return _codex(
        "item.completed", item_id, "mcp_tool_call", tool, arguments=arguments, result="done"
    )


def _show(tmp_path: Path, *events: str) -> tuple[list[str], ParallelDisplay]:
    buffer = StringIO()
    console = Console(file=buffer, force_terminal=False, color_system=None, width=2000)
    display = ParallelDisplay(
        make_display_context(console=console, env={"CI": "1"}), workspace_root=tmp_path
    )
    display.subscriber.notify(PipelineState(phase="development"))
    buffer.truncate(0)
    buffer.seek(0)
    stream_parsed_agent_activity(events, "codex", "codex", display)
    return [line for line in buffer.getvalue().splitlines() if "[activity]" in line], display


@pytest.mark.parametrize(
    "later",
    [
        _codex("item.started", "item_9", "tool_call", "wait", status="in_progress"),
        _call("item_9", "exec", command="git status"),
        _result("item_9", "exec", command="git status"),
    ],
)
def test_a_later_event_does_not_inherit_the_path_of_an_earlier_call(
    tmp_path: Path, later: str
) -> None:
    lines, display = _show(tmp_path, _call("item_1", "read_image", path=_HANDLE), later)

    assert _HANDLE in lines[0]
    assert len(lines) > 1
    assert not [line for line in lines[1:] if _HANDLE in line]
    assert display.subscriber.last_tool_path is None


def test_a_result_keeps_the_path_of_its_own_call(tmp_path: Path) -> None:
    _lines, display = _show(
        tmp_path,
        _call("item_1", "read_image", path=_HANDLE),
        _call("item_2", "read_image", path="docs/other.png"),
        _result("item_1", "read_image", path=_HANDLE),
    )

    assert display.subscriber.last_tool_path == _HANDLE


def test_a_message_does_not_show_the_count_of_the_calls_before_it(tmp_path: Path) -> None:
    message = json.dumps(
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Looking."}}
    )
    first, second, third = (
        _call(item_id, "read_image", path=_HANDLE) for item_id in ("item_1", "item_2", "item_3")
    )
    lines, _display = _show(tmp_path, first, second, message, third)

    assert ["(x" in line for line in lines] == [False, True, False, True]
    assert "Looking." in lines[2]
    assert "(x3)" in lines[3]


def test_a_message_between_two_equal_calls_does_not_restart_their_count(tmp_path: Path) -> None:
    message = json.dumps(
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Looking again."}}
    )
    lines, _display = _show(
        tmp_path,
        _call("item_1", "read_image", path=_HANDLE),
        message,
        _call("item_2", "read_image", path=_HANDLE),
    )

    assert "(x2)" in lines[-1]
    assert not [line for line in lines if "Looking again." in line and _HANDLE in line]
