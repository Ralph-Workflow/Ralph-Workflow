from __future__ import annotations

import json
from collections import deque
from io import StringIO
from typing import TYPE_CHECKING

from rich.console import Console

from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline.activity_stream import stream_parsed_agent_activity

if TYPE_CHECKING:
    from pathlib import Path


def _step(index: int, step_type: str, **fields: object) -> str:
    step = {"step_index": index, "state": "DONE", "step_type": step_type, **fields}
    return json.dumps({"event": "step_update", "step_update": step})


def test_an_answer_without_text_is_shown_only_when_it_failed(tmp_path: Path) -> None:
    buffer = StringIO()
    console = Console(file=buffer, force_terminal=False, color_system=None, width=200)
    display = ParallelDisplay(
        make_display_context(console=console, env={"CI": "1"}), workspace_root=tmp_path
    )
    raw: deque[str] = deque()
    events = [
        _step(1, "agent_response", text_delta="Two units are done.", usage={"total_tokens": 9}),
        _step(2, "agent_response", usage={"total_tokens": 7}),
        _step(3, "system_message"),
        _step(4, "agent_response", usage={"total_tokens": 5}, error="model overloaded"),
    ]

    stream_parsed_agent_activity(iter(events), "agy", "agy", display, raw_output_sink=raw)
    display.flush_blocks()

    shown = buffer.getvalue()
    assert "Two units are done." in shown
    assert "system_message" in shown
    assert "model overloaded" in shown
    assert "agent_response" not in shown
    assert list(raw) == events
