from __future__ import annotations

import json
from collections import Counter
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.protocol.capability_mapping import McpCapability
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.protocol.startup import PermanentPreflightError, ensure_required_tools
from ralph.mcp.server.runtime import JsonRpcRequest, McpServer, ServerState
from ralph.mcp.tool_contract import visible_owned_tool_names
from ralph.mcp.tools.bridge import build_ralph_tool_registry
from ralph.mcp.transport.kimi import kimi_mcp_config
from ralph.mcp.transport.nanocoder import build_nanocoder_mcp_config
from ralph.workspace.fs import FsWorkspace
from tests._support.typed_accessors import must_dict_list, must_mapping, must_str

if TYPE_CHECKING:
    from pathlib import Path

_ENDPOINT = "http://127.0.0.1:9999/mcp"


def _session() -> AgentSession:
    return AgentSession(
        session_id="session",
        run_id="run",
        drain="development",
        capabilities={capability.value for capability in McpCapability},
    )


def _server(tmp_path: Path) -> McpServer:
    session = _session()
    workspace = FsWorkspace(tmp_path)
    return McpServer(session, workspace, build_ralph_tool_registry(session, workspace))


def _request(server: McpServer, method: str, params: dict[str, object]) -> dict[str, object]:
    response, _ = server.handle_request(
        JsonRpcRequest(jsonrpc="2.0", method=method, msg_id=1, params=params), ServerState.RUNNING
    )
    assert response is not None
    assert response.error is None, response.error
    return dict(must_mapping(response.result))


def _listed_names(server: McpServer) -> list[str]:
    return [
        must_str(tool["name"])
        for tool in must_dict_list(_request(server, "tools/list", {})["tools"])
    ]


def test_every_tool_is_listed_once_under_its_plain_name(tmp_path: Path) -> None:
    names = _listed_names(_server(tmp_path))

    assert {"read_file", "exec", "ralph_submit_md_artifact"} <= set(names)
    assert [name for name in names if name.startswith("mcp__ralph__")] == []
    assert [name for name, count in Counter(names).items() if count > 1] == []


def test_the_start_check_requires_exactly_the_listed_names(tmp_path: Path) -> None:
    required = visible_owned_tool_names(_session(), FsWorkspace(tmp_path))

    assert sorted(required) == sorted(_listed_names(_server(tmp_path)))


def test_the_start_check_refuses_a_tool_that_is_listed_twice() -> None:
    ensure_required_tools(["read_file"], ["read_file", "exec"])

    with pytest.raises(PermanentPreflightError, match="read_file"):
        ensure_required_tools(["read_file"], ["read_file", "exec", "read_file"])


@pytest.mark.parametrize("name", ["read_file", "mcp__ralph__read_file"])
def test_a_tool_can_be_called_by_its_plain_and_by_its_long_name(tmp_path: Path, name: str) -> None:
    (tmp_path / "note.txt").write_text("the content", encoding="utf-8")

    result = _request(
        _server(tmp_path), "tools/call", {"name": name, "arguments": {"path": "note.txt"}}
    )

    assert result.get("isError") is not True
    assert "the content" in json.dumps(result)


def test_nanocoder_may_call_every_listed_tool_by_its_plain_name(tmp_path: Path) -> None:
    listed = _listed_names(_server(tmp_path))

    text, _ = build_nanocoder_mcp_config(None, _ENDPOINT, always_allow=tuple(listed))

    ralph = must_mapping(must_mapping(must_mapping(json.loads(text))["mcpServers"])["ralph"])
    allowed = ralph["alwaysAllow"]
    assert isinstance(allowed, list)
    assert set(listed) <= set(allowed)


def test_kimi_gets_no_tool_filter_that_could_hide_a_plain_name() -> None:
    config = must_mapping(json.loads(kimi_mcp_config(_ENDPOINT)))

    ralph = must_mapping(must_mapping(config["mcpServers"])["ralph"])
    assert set(ralph) == {"url", "toolTimeoutMs"}
