from __future__ import annotations

from io import StringIO
from typing import TYPE_CHECKING

import pytest
from rich.console import Console

from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline.agent_chain_state import AgentChainState
from ralph.pipeline.state import PipelineState

if TYPE_CHECKING:
    from pathlib import Path


def _state(phase: str, *, agent_index: int = 0) -> PipelineState:
    return PipelineState(
        phase=phase,
        phase_chains={
            "development_commit": AgentChainState(
                agents=["codex/low", "pi/other"], current_index=agent_index
            ),
            "development_analysis": AgentChainState(agents=["codex/medium"]),
        },
    )


@pytest.mark.parametrize(
    "following",
    [_state("development_analysis"), _state("development_commit", agent_index=1)],
    ids=["next phase", "next agent of the same phase"],
)
def test_the_last_call_of_an_ended_agent_is_not_shown_again(
    tmp_path: Path, following: PipelineState
) -> None:
    shown = StringIO()
    console = Console(file=shown, force_terminal=False, color_system=None, width=2000)
    display = ParallelDisplay(
        make_display_context(console=console, env={"CI": "1"}), workspace_root=tmp_path
    )
    display.subscriber.notify(_state("development_commit"))
    display.subscriber.record_activity(
        unit_id="run",
        line="RUN declare_complete (summary=commit_message)",
        agent_name="codex/low",
        tool_name="declare_complete",
    )

    display.subscriber.notify(following)
    display.stop()

    assert shown.getvalue().count("declare_complete") == 1
    assert display.subscriber.last_tool_name is None


def test_a_state_change_within_one_agents_turn_keeps_its_current_call(tmp_path: Path) -> None:
    console = Console(file=StringIO(), force_terminal=False, color_system=None, width=2000)
    display = ParallelDisplay(
        make_display_context(console=console, env={"CI": "1"}), workspace_root=tmp_path
    )
    display.subscriber.notify(_state("development_commit"))
    display.subscriber.record_activity(
        unit_id="run", line="RUN read_file", agent_name="codex/low", tool_name="read_file"
    )

    display.subscriber.notify(_state("development_commit"))
    display.stop()

    assert display.subscriber.last_tool_name == "read_file"
