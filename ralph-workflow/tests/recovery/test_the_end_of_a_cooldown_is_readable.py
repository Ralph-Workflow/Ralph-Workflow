from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from loguru import logger

import ralph.cli.commands.commit as commit_cli
from ralph.agents.invoke import QuotaExhaustedError
from ralph.agents.registry import AgentRegistry
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline.plumbing.commit_plumbing import run_commit_plumbing
from ralph.policy.models import AgentsPolicy
from ralph.recovery.cooldown_end_text import cooldown_end_text
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.timeout_seconds(5)

_NOW = datetime(2026, 12, 30, 13, 50, 45, tzinfo=UTC)
_UPTIME_SECONDS = 370_748.301


def _clock() -> FakeClock:
    return FakeClock(start=_UPTIME_SECONDS, wall_time=_NOW)


def _local_time(after: timedelta) -> str:
    return f"{(_NOW + after).astimezone():%H:%M}"


@pytest.mark.parametrize(
    ("left_ms", "minutes"), [(240_000, 4), (61_000, 2), (1, 1), (18_000_000, 300), (-5_000, 0)]
)
def test_the_end_is_a_time_of_day_and_the_minutes_left(left_ms: int, minutes: int) -> None:
    until_ms = int(_UPTIME_SECONDS * 1000) + left_ms

    assert cooldown_end_text(until_ms, _clock()) == (
        f"{_local_time(timedelta(milliseconds=max(0, left_ms)))}, {minutes} min left"
    )


def test_the_retry_message_names_when_the_agent_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refusing_agent(
        config: AgentConfig, _prompt_file: str, *, options: object
    ) -> Iterator[str]:
        del options
        raise QuotaExhaustedError(config.cmd, "The Token Plan usage limit has been reached. (2067)")

    def _no_probe(_config: UnifiedConfig, *, trusted_parent: Path | None = None) -> None:
        del trusted_parent

    monkeypatch.setattr(commit_cli, "invoke_agent", _refusing_agent)
    monkeypatch.setattr(
        "ralph.recovery.dead_agent_probe.production_dead_agent_probe_runner", _no_probe
    )
    agents = {"opencode": AgentConfig(cmd="opencode", transport=AgentTransport.OPENCODE)}
    display_context = make_display_context()
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", format="{message}")
    try:
        run_commit_plumbing(
            diff="diff --git a/a.py b/a.py\n+x = 1\n",
            repo_root=tmp_path,
            chain_config=commit_cli.CommitChainConfig(
                registry=AgentRegistry.from_config(UnifiedConfig(agents=agents)),
                agents=list(agents),
                verbose=False,
                agents_policy=AgentsPolicy(),
                general_config=UnifiedConfig(general=GeneralConfig(max_same_agent_retries=0)),
            ),
            display_context=display_context,
            pipeline_deps=make_test_pipeline_deps(display_context, recovery_clock=_clock()),
        )
    finally:
        logger.remove(sink)

    message = next(line for line in lines if line.startswith("Stopping agent"))
    ends = {_local_time(timedelta(seconds=left)) for left in range(61)}
    assert any(f"on cooldown until {end}, 1 min left (reason=" in message for end in ends)
