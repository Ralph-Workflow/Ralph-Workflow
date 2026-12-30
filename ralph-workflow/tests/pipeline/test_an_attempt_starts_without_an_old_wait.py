from __future__ import annotations

import importlib
from io import StringIO
from typing import TYPE_CHECKING

import pytest
from rich.console import Console

from ralph.agents.idle_watchdog import WaitingStatusEvent, WaitingStatusKind
from ralph.agents.registry import AgentRegistry
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline import effect_executor
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture(autouse=True, scope="module")
def _loaded_telemetry() -> None:
    importlib.import_module("ralph.telemetry")


def test_an_attempt_starts_without_an_old_wait(tmp_path: Path) -> None:
    console = Console(file=StringIO(), force_terminal=False, width=120, color_system=None)
    context = make_display_context(console=console, env={"CI": "1"})
    display = ParallelDisplay(context, workspace_root=tmp_path)
    display.subscriber.record_waiting_status(
        WaitingStatusEvent(
            kind=WaitingStatusKind.ENTERED,
            cumulative_seconds=0.0,
            current_run_seconds=0.0,
            idle_elapsed_seconds=300.0,
            ceiling_seconds=1800.0,
            suspect_threshold_seconds=None,
            stall_active=False,
        ),
        unit_id="dev",
        agent_name="dev",
    )
    assert display.watchdog_attention == "waiting"
    seen: list[tuple[str | None, str | None]] = []

    def _invoke(*_args: object, **_kwargs: object) -> Iterator[str]:
        seen.append((display.watchdog_attention, display.subscriber.waiting_status_line))
        return iter(())

    config = UnifiedConfig(agents={"dev": AgentConfig(cmd="dev")})
    effect_executor.execute_agent_effect(
        InvokeAgentEffect(agent_name="dev", phase="development", prompt_file="PROMPT.md"),
        config,
        make_test_pipeline_deps(context, registry_factory=AgentRegistry.from_config),
        WorkspaceScope(tmp_path),
        display=display,
        display_context=context,
        invoke_agent=_invoke,
        attempt_finalizer=None,
    )

    assert seen[0] == (None, None)
