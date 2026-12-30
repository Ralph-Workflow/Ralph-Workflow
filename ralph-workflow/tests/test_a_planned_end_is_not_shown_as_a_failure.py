from __future__ import annotations

import json
from io import StringIO
from typing import TYPE_CHECKING

import pytest
from rich.console import Console

from ralph.agents.invoke import TURN_BOUNDARY_MARKER
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline.activity_stream import stream_parsed_agent_activity
from ralph.pipeline.state import PipelineState

if TYPE_CHECKING:
    from pathlib import Path

_ENDED_BY_RALPH = [TURN_BOUNDARY_MARKER, "", "error: interrupted"]


def _result(status: str = "ERROR", error: str = "interrupted") -> str:
    result: dict[str, object] = {
        "status": status,
        "error": error,
        "duration_seconds": 129.2182,
        "num_turns": 1,
    }
    result["finished_reason"] = error
    frame: dict[str, object] = {"event": "result", "result": result}
    return json.dumps(frame)


def _shown(tmp_path: Path, lines: list[str]) -> str:
    shown = StringIO()
    console = Console(file=shown, force_terminal=False, color_system=None, width=2000)
    context = make_display_context(console=console, env={"CI": "1"})
    display = ParallelDisplay(context, workspace_root=tmp_path)
    display.subscriber.notify(PipelineState(phase="development_commit"))
    stream_parsed_agent_activity(lines, "agy", "agy/gemini", display, display_context=context)
    display.stop()
    return shown.getvalue()


def test_a_session_ralph_ended_after_its_completion_is_shown_as_ended(tmp_path: Path) -> None:
    shown = _shown(tmp_path, [*_ENDED_BY_RALPH, _result()])

    assert "session ended by Ralph after completion (129.22s, 1 turn)" in shown
    for failure in ("FAIL", "ERROR", "interrupted", TURN_BOUNDARY_MARKER):
        assert failure not in shown


def test_text_before_the_planned_end_is_still_shown(tmp_path: Path) -> None:
    shown = _shown(tmp_path, ["the last words", *_ENDED_BY_RALPH, _result()])

    assert "the last words" in shown


def test_an_agent_that_writes_exit_after_the_planned_end_is_shown(tmp_path: Path) -> None:
    shown = _shown(tmp_path, [TURN_BOUNDARY_MARKER, "Leave the shell with", "/exit", _result()])

    assert "/exit" in shown


@pytest.mark.parametrize(
    ("lines", "error"),
    [
        pytest.param(["error: interrupted", _result()], "interrupted", id="no completion"),
        pytest.param([*_ENDED_BY_RALPH, _result(error="disk full")], "disk full", id="other error"),
        pytest.param(
            [_result(error="quota exceeded"), *_ENDED_BY_RALPH], "quota exceeded", id="error before"
        ),
    ],
)
def test_every_other_failed_result_stays_visible(
    tmp_path: Path, lines: list[str], error: str
) -> None:
    shown = _shown(tmp_path, lines)

    assert f"FAIL {error}" in shown
    assert "result ERROR (129.22s, 1 turn)" in shown
