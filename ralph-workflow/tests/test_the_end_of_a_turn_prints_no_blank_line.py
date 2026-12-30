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


def test_a_pi_turn_ends_without_an_empty_status_line(tmp_path: Path) -> None:
    call = {"type": "toolCall", "id": "call-1", "name": "exec", "arguments": {"command": "date"}}
    message = {"role": "assistant", "stopReason": "toolUse", "content": [call]}
    lines = [
        json.dumps({"type": "message_end", "message": message}),
        json.dumps({"type": "turn_end", "message": message, "toolResults": []}),
    ]
    shown = StringIO()
    console = Console(file=shown, force_terminal=False, color_system=None, width=2000)
    context = make_display_context(console=console, env={"CI": "1"})
    display = ParallelDisplay(context, workspace_root=tmp_path)
    display.subscriber.notify(PipelineState(phase="development"))
    stream_parsed_agent_activity(lines, "pi", "pi/minimax/M3", display, display_context=context)
    display.stop()

    output = shown.getvalue()
    assert "exec" in output
    assert "[status-content]" not in output
