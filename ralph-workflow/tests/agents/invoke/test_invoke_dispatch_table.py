from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke import InvokeOptions, invoke_agent
from ralph.agents.registry import AgentRegistry
from ralph.config.agent_config import AgentConfig
from ralph.config.enums import AgentTransport
from ralph.config.models import UnifiedConfig
from ralph.mcp.protocol.env import MCP_ENDPOINT_ENV

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture(autouse=True)
def setup_default_registry() -> None:
    AgentRegistry.from_config(UnifiedConfig())


@contextmanager
def _no_host_process_scan(_prefix: str, *, owner_pid: int) -> Iterator[dict[str, str]]:
    del owner_pid
    yield {}


@pytest.fixture(autouse=True)
def _routing_never_scans_the_host_process_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ralph.agents.invoke.reaped_process_scope", _no_host_process_scan)


def test_invoke_dispatch_table(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(str(MCP_ENDPOINT_ENV), raising=False)
    prompt_file = tmp_path / "PROMPT.md"
    prompt_file.write_text("hello", encoding="utf-8")

    pty_called = []
    sub_called = []

    monkeypatch.setattr(
        "ralph.agents.invoke.run_pty_and_read_lines",
        lambda cmd, ctx, extras=None: pty_called.append(cmd) or iter(["pty line"]),
    )
    monkeypatch.setattr(
        "ralph.agents.invoke.run_subprocess_and_read_lines",
        lambda cmd, ctx: sub_called.append(cmd) or iter(["sub line"]),
    )

    options = InvokeOptions(
        workspace_path=tmp_path,
        show_progress=False,
        workspace_monitor_factory=lambda *args, **kwargs: None,
    )

    def check_routing(config: AgentConfig) -> str:
        pty_called.clear()
        sub_called.clear()
        _ = list(invoke_agent(config, str(prompt_file), options=options))
        if pty_called:
            return "pty"
        elif sub_called:
            return "subprocess"
        return "none"

    config_claude = AgentConfig(cmd="claude", transport=AgentTransport.CLAUDE_INTERACTIVE)
    assert check_routing(config_claude) == "pty"

    config_agy = AgentConfig(cmd="agy", transport=AgentTransport.AGY)
    assert check_routing(config_agy) == "pty"

    config_nanocoder = AgentConfig(cmd="nanocoder", transport=AgentTransport.NANOCODER)
    assert check_routing(config_nanocoder) == "pty"

    config_headless = AgentConfig(cmd="claude -p", transport=AgentTransport.CLAUDE)
    assert check_routing(config_headless) == "subprocess"

    config_codex = AgentConfig(cmd="codex exec", transport=AgentTransport.CODEX)
    assert check_routing(config_codex) == "subprocess"

    config_unregistered = AgentConfig(
        cmd="unregistered-claude", transport=AgentTransport.CLAUDE_INTERACTIVE
    )
    assert check_routing(config_unregistered) == "subprocess"
