from __future__ import annotations

from pathlib import Path

import pytest

from ralph.config.mcp_models import McpConfig, MediaConfig
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server import runtime as server_runtime
from ralph.mcp.upstream.config import UPSTREAM_MCP_CONFIG_ENV
from ralph.workspace.fs import FsWorkspace
from tests._support.typed_accessors import must_dict_list, must_mapping, must_str

_MEDIA_CAPABILITIES = {
    "WorkspaceRead",
    "ArtifactSubmit",
    "ArtifactPlanWrite",
    "RunReportProgress",
    "WorkspaceWriteAny",
    "WorkspaceMetadataRead",
    "WorkspaceEdit",
    "WorkspaceDelete",
    "GitStatusRead",
    "GitDiffRead",
    "ProcessExecBounded",
    "EnvRead",
    "WebSearch",
    "WebVisit",
    "WebDownload",
    "media.read",
    "media.capture",
}


@pytest.fixture(autouse=True)
def _isolate_from_upstream_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(UPSTREAM_MCP_CONFIG_ENV, raising=False)


def _server(
    tmp_path: Path,
    config: McpConfig,
    capabilities: set[str] = _MEDIA_CAPABILITIES,
) -> server_runtime.McpServer:
    session = AgentSession(
        session_id="session-multimodal",
        run_id="run-multimodal",
        drain="development",
        capabilities=capabilities,
    )
    workspace = FsWorkspace(tmp_path)
    bridge = server_runtime.build_ralph_tool_registry(session, workspace, mcp_config=config)
    return server_runtime.McpServer(session, workspace, bridge)


def _tool_descriptions(server: server_runtime.McpServer) -> dict[str, str]:
    _, state = server.handle_request(
        server_runtime.JsonRpcRequest(
            jsonrpc="2.0",
            method="initialize",
            msg_id=1,
            params={"capabilities": {}},
        ),
        server_runtime.ServerState.UNINITIALIZED,
    )
    response, _ = server.handle_request(
        server_runtime.JsonRpcRequest(jsonrpc="2.0", method="tools/list", msg_id=2),
        state,
    )
    assert response is not None
    tools_result = must_mapping(response.result)
    return {
        must_str(tool["name"]): must_str(tool["description"])
        for tool in must_dict_list(tools_result["tools"])
    }


def _tool_names(server: server_runtime.McpServer) -> set[str]:
    return set(_tool_descriptions(server))


def test_default_media_surface_is_visible_without_client_capability(tmp_path: Path) -> None:
    tool_names = _tool_names(_server(tmp_path, McpConfig()))

    assert "read_media" in tool_names
    assert "read_image" in tool_names
    assert "media_capture" not in tool_names


def test_capture_is_visible_only_with_a_resolved_design_system_policy(tmp_path: Path) -> None:
    policy_path = tmp_path / "docs/ralph-workflow-policy/design-system-policy.md"
    policy_path.parent.mkdir(parents=True)
    policy_path.write_text(
        "\n".join(
            (
                "RALPH-FACT: design_capture_command: bin/capture --target={target}",
                "RALPH-FACT: narrow_viewport: 375x812",
                "RALPH-FACT: wide_viewport: 1440x900",
                "RALPH-FACT: themes: light,dark",
                "RALPH-FACT: states: default,empty,loading,error,overflow",
            )
        ),
        encoding="utf-8",
    )

    tool_names = _tool_names(_server(tmp_path, McpConfig()))

    assert "media_capture" in tool_names


def test_the_capture_tool_says_who_waits_for_the_page(tmp_path: Path) -> None:
    policy_path = tmp_path / "docs/ralph-workflow-policy/design-system-policy.md"
    policy_path.parent.mkdir(parents=True)
    policy_path.write_text(
        "RALPH-FACT: design_capture_command: bin/capture --target={target}\n"
        "RALPH-FACT: narrow_viewport: 375x812\n"
        "RALPH-FACT: wide_viewport: 1440x900\n"
        "RALPH-FACT: themes: light,dark\n"
        "RALPH-FACT: states: default,empty,loading,error,overflow\n",
        encoding="utf-8",
    )

    description = _tool_descriptions(_server(tmp_path, McpConfig()))["media_capture"]

    assert "does not wait for the page" in description
    assert "correct the command that design_capture_command names" in description


def test_capture_requires_the_media_capture_capability(tmp_path: Path) -> None:
    policy_path = tmp_path / "docs/ralph-workflow-policy/design-system-policy.md"
    policy_path.parent.mkdir(parents=True)
    policy_path.write_text(
        "\n".join(
            (
                "RALPH-FACT: design_capture_command: bin/capture --target={target}",
                "RALPH-FACT: narrow_viewport: 375x812",
                "RALPH-FACT: wide_viewport: 1440x900",
                "RALPH-FACT: themes: light,dark",
                "RALPH-FACT: states: default,empty,loading,error,overflow",
            )
        ),
        encoding="utf-8",
    )

    capabilities = _MEDIA_CAPABILITIES - {"media.read"}
    tool_names = _tool_names(_server(tmp_path, McpConfig(), capabilities))

    assert "media_capture" in tool_names
    assert "read_media" not in tool_names


def test_explicit_media_disabled_keeps_media_tools(tmp_path: Path) -> None:
    config = McpConfig(media=MediaConfig(enabled=False))
    tool_names = _tool_names(_server(tmp_path, config))

    assert "read_media" in tool_names
    assert "read_image" in tool_names
    assert "media_capture" not in tool_names


def test_explicit_disabled_media_surface_matches_default(tmp_path: Path) -> None:
    default_names = _tool_names(_server(tmp_path, McpConfig()))
    disabled_names = _tool_names(_server(tmp_path, McpConfig(media=MediaConfig(enabled=False))))

    assert "read_file" in default_names
    assert "read_file" in disabled_names
    assert "read_media" in default_names and "read_media" in disabled_names
    assert "read_image" in default_names and "read_image" in disabled_names
    assert "media_capture" not in default_names and "media_capture" not in disabled_names
    assert disabled_names == default_names
