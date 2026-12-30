from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke import InvokeOptions, invoke_agent
from ralph.config.enums import AgentTransport, JsonParserType
from ralph.config.models import AgentConfig
from ralph.mcp.transport.pi import SESSION_LIMIT_MS_ENV

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from ralph.agents.invoke import AgentRunCtx


@pytest.mark.parametrize(("limit_seconds", "told"), [(5340.0, "5340000"), (None, None)])
def test_an_agent_is_told_its_session_limit_only_when_it_has_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, limit_seconds: float | None, told: str | None
) -> None:
    launched_with: list[dict[str, str]] = []

    def _launch(_cmd: list[str], ctx: AgentRunCtx) -> Iterator[str]:
        launched_with.append(dict(ctx.extra_env or {}))
        yield "done"

    monkeypatch.setattr("ralph.agents.invoke.run_subprocess_and_read_lines", _launch)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("work", encoding="utf-8")
    config = AgentConfig(
        cmd="codex exec", json_parser=JsonParserType.CODEX, transport=AgentTransport.CODEX
    )

    list(
        invoke_agent(
            config,
            str(prompt),
            options=InvokeOptions(workspace_path=tmp_path, max_session_seconds=limit_seconds),
        )
    )

    assert [env.get(SESSION_LIMIT_MS_ENV) for env in launched_with] == [told]
