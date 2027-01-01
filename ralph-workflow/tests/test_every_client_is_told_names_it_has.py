from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest

from ralph.agents.parsers.cursor import CursorParser
from ralph.config.enums import AgentTransport
from ralph.mcp.protocol.capability_mapping import McpCapability
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.runtime import JsonRpcRequest, McpServer, ServerState
from ralph.mcp.tools.bridge import build_ralph_tool_registry
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_ENV, tool_name_prefix_for_transport
from ralph.mcp.tools.names import RalphToolName
from ralph.prompts.master_prompt import build_master_prompt
from ralph.workspace.fs import FsWorkspace
from tests._support.typed_accessors import must_dict_list, must_mapping, must_str

if TYPE_CHECKING:
    from pathlib import Path

_DISTINCT_NAMES = "|".join(
    sorted((tool.value for tool in RalphToolName if "_" in tool.value), key=len, reverse=True)
)
_MENTION = re.compile(rf"(?<![\w./-])[\w-]*?(?:{_DISTINCT_NAMES})(?![\w/-]|\.\w)")


def _tool_list(root: Path) -> list[dict[str, object]]:
    session = AgentSession(
        session_id="session",
        run_id="run",
        drain="development",
        capabilities={capability.value for capability in McpCapability},
    )
    workspace = FsWorkspace(root)
    server = McpServer(session, workspace, build_ralph_tool_registry(session, workspace))
    response, _ = server.handle_request(
        JsonRpcRequest(jsonrpc="2.0", method="tools/list", msg_id=1, params={}),
        ServerState.RUNNING,
    )
    assert response is not None
    return must_dict_list(must_mapping(response.result)["tools"])


@pytest.mark.parametrize("transport", AgentTransport)
def test_every_name_a_client_reads_is_one_it_can_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport: AgentTransport
) -> None:
    prefix = tool_name_prefix_for_transport(transport)
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, prefix)
    tools = _tool_list(tmp_path)
    callable_names = {f"{prefix}{must_str(tool['name'])}" for tool in tools}
    texts = [
        json.dumps([{**tool, "name": ""} for tool in tools]).replace("\\n", "\n"),
        *(
            build_master_prompt(
                planning_style=planning_style,
                master_prompt_path="master.md",
                product_criteria_path="PROMPT.md",
                transport=transport,
            )
            for planning_style in (True, False)
        ),
    ]

    mentioned = [set(_MENTION.findall(text)) for text in texts]

    assert all(mentioned)
    assert set().union(*mentioned) - callable_names == set()


@pytest.mark.parametrize("listed", ["read_file", "ralph_submit_md_artifact"])
def test_a_ralph_tool_called_by_cursor_is_recognized_as_one(listed: str) -> None:
    args = {
        "name": f"ralph-{listed}",
        "providerIdentifier": "ralph",
        "toolName": listed,
        "args": {"path": "a"},
    }
    frame = {
        "type": "tool_call",
        "subtype": "started",
        "call_id": "1",
        "tool_call": {"mcpToolCall": {"args": args}},
    }

    (call,) = CursorParser().parse(iter([json.dumps(frame)]))

    assert call.metadata["tool"] == f"mcp__ralph__{listed}"


def test_a_tool_of_another_server_keeps_its_name_in_a_cursor_call() -> None:
    args = {"name": "docs-read_file", "providerIdentifier": "docs", "toolName": "read_file"}
    frame = {
        "type": "tool_call",
        "subtype": "started",
        "call_id": "1",
        "tool_call": {"mcpToolCall": {"args": args}},
    }

    (call,) = CursorParser().parse(iter([json.dumps(frame)]))

    assert call.metadata["tool"] == "read_file"
