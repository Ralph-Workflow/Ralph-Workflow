from __future__ import annotations

import sqlite3

import pytest

from ralph.mcp.tools.bridge import (
    ToolBridge,
    ToolDefinition,
    ToolDispatchError,
    ToolMetadata,
)
from ralph.mcp.tools.client_tool_names import CLIENT_TOOL_NAME_PREFIXES, TOOL_NAME_PREFIX_ENV


class _Refuses:
    def check_capability(self, capability: str) -> object:
        del capability
        return "denied"


def _bridge(name: str, error: Exception) -> ToolBridge:
    def fail(session: object, workspace: object, params: dict[str, object]) -> object:
        del session, workspace, params
        raise error

    bridge = ToolBridge()
    bridge.register(
        ToolMetadata(
            definition=ToolDefinition(name=name, description="", input_schema={"type": "object"}),
            required_capability="WorkspaceRead",
        ),
        fail,
    )
    return bridge


@pytest.mark.parametrize("prefix", ["", *CLIENT_TOOL_NAME_PREFIXES])
@pytest.mark.parametrize("error", [ValueError("no such page"), sqlite3.DatabaseError("damaged")])
def test_a_failure_names_the_tool_as_the_client_shows_it(
    monkeypatch: pytest.MonkeyPatch, prefix: str, error: Exception
) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, prefix)

    with pytest.raises(ToolDispatchError, match=rf"^Tool '{prefix}read_image' failed: {error}$"):
        _bridge("read_image", error).dispatch("read_image")


def test_a_missing_permission_names_the_tool_as_the_client_shows_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, "ralph_")

    with pytest.raises(ToolDispatchError, match="^Tool 'ralph_read_image' requires capability"):
        _bridge("read_image", ValueError()).dispatch("read_image", host_session=_Refuses())


def test_a_tool_the_client_may_rename_keeps_its_own_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, "ralph_")
    name = "docs.search/" + "x" * 80

    with pytest.raises(ToolDispatchError, match=f"^Tool '{name}' failed: gone$"):
        _bridge(name, ValueError("gone")).dispatch(name)
