from __future__ import annotations

import json
from collections import deque
from io import StringIO
from typing import TYPE_CHECKING

import pytest
from rich.console import Console

from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline.activity_stream import stream_parsed_agent_activity
from ralph.pipeline.state import PipelineState

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


def _event(event: str = "item.completed", **fields: object) -> str:
    return json.dumps({"type": event, "item": {"id": "item_3", "type": "tool_call", **fields}})


_TEXT = json.dumps(
    {"type": "item.completed", "item": {"type": "agent_message", "text": "Building."}}
)


def _shown(tmp_path: Path, *events: str, seconds_apart: float = 1.0) -> tuple[list[str], list[str]]:
    buffer = StringIO()
    console = Console(file=buffer, force_terminal=False, color_system=None, width=2000)
    display = ParallelDisplay(
        make_display_context(console=console, env={"CI": "1"}), workspace_root=tmp_path
    )
    display.subscriber.notify(PipelineState(phase="development"))
    buffer.truncate(0)
    buffer.seek(0)
    now = [0.0]
    raw: deque[str] = deque()

    def arriving() -> Iterator[str]:
        for event in events:
            now[0] += seconds_apart
            yield event

    stream_parsed_agent_activity(
        arriving(), "codex", "codex", display, raw_output_sink=raw, monotonic=lambda: now[0]
    )
    lines = [line for line in buffer.getvalue().splitlines() if "[activity]" in line]
    return lines, list(raw)


@pytest.mark.parametrize("tool", ["exec", "wait"])
@pytest.mark.parametrize("event", ["item.started", "item.completed"])
def test_a_wrapper_event_without_content_is_not_shown_but_still_read(
    tmp_path: Path, tool: str, event: str
) -> None:
    empty = _event(event, tool=tool)

    lines, raw = _shown(tmp_path, _TEXT, empty, empty)

    assert [line for line in lines if f"tool={tool}" in line] == []
    assert raw == [_TEXT, empty, empty]


@pytest.mark.parametrize(
    "event",
    [
        _event(tool="wait", status="failed"),
        _event(tool="wait", status="completed"),
        _event(tool="exec", error="boom"),
        _event(tool="exec", output="done"),
        _event(tool="exec", something_new=1),
        _event(tool="collaborationspawn_agent"),
        _event(tool="view_image"),
        json.dumps(
            {"type": "item.updated", "item": {"id": "1", "type": "tool_call", "tool": "wait"}}
        ),
        json.dumps(
            {
                "type": "item.completed",
                "error": "boom",
                "item": {"id": "1", "type": "tool_call", "tool": "wait"},
            }
        ),
    ],
)
def test_an_event_that_may_say_something_is_shown(tmp_path: Path, event: str) -> None:
    without, _raw = _shown(tmp_path, _TEXT)
    lines, _raw = _shown(tmp_path, _TEXT, event)

    assert len(lines) == len(without) + 1


def test_a_long_wait_still_shows_that_the_agent_is_active(tmp_path: Path) -> None:
    waits = [_event(tool="wait")] * 12

    lines, _raw = _shown(tmp_path, _TEXT, *waits, seconds_apart=10.0)

    assert len([line for line in lines if "tool=wait" in line]) == 4
    assert not [line for line in lines if "[output]" in line]
