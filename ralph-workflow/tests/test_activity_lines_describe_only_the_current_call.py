from __future__ import annotations

import json
from io import StringIO
from typing import TYPE_CHECKING

from rich.console import Console

from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline.activity_stream import stream_parsed_agent_activity
from ralph.pipeline.state import PipelineState

if TYPE_CHECKING:
    from pathlib import Path

_IMAGE = "ralph://media/a0d79cd5"


def _event(kind: str, item_id: str, item_type: str, tool: str, **rest: object) -> str:
    item = {"id": item_id, "type": item_type, "tool": tool, **rest}
    return json.dumps({"type": kind, "item": item})


def _call(item_id: str, tool: str, arguments: dict[str, object]) -> list[str]:
    return [
        _event("item.started", item_id, "mcp_tool_call", tool, arguments=arguments),
        _event(
            "item.completed",
            item_id,
            "mcp_tool_call",
            tool,
            arguments=arguments,
            result={"content": [{"type": "text", "text": "done"}]},
            status="completed",
        ),
    ]


def _wrapper(item_id: str, tool: str) -> list[str]:
    return [
        _event("item.started", item_id, "tool_call", tool),
        _event("item.completed", item_id, "tool_call", tool),
    ]


def _activity(tmp_path: Path, lines: list[str]) -> list[str]:
    shown = StringIO()
    console = Console(file=shown, force_terminal=False, color_system=None, width=2000)
    context = make_display_context(console=console, env={"CI": "1"})
    display = ParallelDisplay(context, workspace_root=tmp_path)
    display.subscriber.notify(PipelineState(phase="development"))
    stream_parsed_agent_activity(lines, "codex", "codex/gpt", display, display_context=context)
    display.stop()
    return [line for line in shown.getvalue().splitlines() if "[activity]" in line]


def test_a_call_without_a_path_does_not_show_the_previous_calls_path(tmp_path: Path) -> None:
    activity = _activity(
        tmp_path,
        [*_call("1", "read_media", {"path": _IMAGE}), *_call("2", "exec", {"command": "make"})],
    )

    commands = [line for line in activity if "exec" in line]
    assert commands
    assert not [line for line in commands if _IMAGE in line]


def test_events_that_only_name_a_tool_are_not_shown_as_activity(tmp_path: Path) -> None:
    call = _call("1", "read_media", {"path": _IMAGE})

    with_wrappers = _activity(tmp_path, [*call, *_wrapper("2", "exec"), *_wrapper("3", "wait")])

    assert not [line for line in with_wrappers if "tool=" in line]


def test_the_result_of_a_call_is_not_counted_as_another_call(tmp_path: Path) -> None:
    activity = _activity(tmp_path, _call("1", "read_media", {"path": _IMAGE}))

    assert activity
    assert not [line for line in activity if "(x2)" in line]


def test_a_call_that_really_repeats_is_still_counted(tmp_path: Path) -> None:
    activity = _activity(
        tmp_path,
        [*_call("1", "exec", {"command": "make"}), *_call("2", "exec", {"command": "make"})],
    )

    assert any("(x2)" in line for line in activity)
