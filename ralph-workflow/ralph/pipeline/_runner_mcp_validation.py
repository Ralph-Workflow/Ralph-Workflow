from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

import ralph.mcp.transport.agy as agy_transport_module
import ralph.mcp.transport.claude as claude_transport_module
from ralph.mcp.session_plan import effective_session_mcp_plan_from_servers
from ralph.mcp.transport import common as transport_common_module
from ralph.mcp.upstream.agent_probe import AgentProbeReport, probe_agent_transports
from ralph.mcp.upstream.models import UpstreamCallError
from ralph.mcp.upstream.tool_catalog_cache import (
    cache_tool_catalog,
    clear_tool_catalog,
    collect_tool_catalog,
    get_tool_catalog,
)
from ralph.mcp.upstream.validation import (
    UpstreamValidationError,
    strict_mode_from_env,
    validate_upstream_mcp_servers,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path
    from typing import Protocol

    from ralph.mcp.upstream.config import UpstreamMcpServer
    from ralph.mcp.upstream.upstream_tool import UpstreamTool
    from ralph.mcp.upstream.validation import UpstreamValidationReport

    class _ValidateMcpFn(Protocol):
        def __call__(
            self, servers: Iterable[UpstreamMcpServer], *, strict: bool
        ) -> UpstreamValidationReport: ...

    class _ProbeTransportsFn(Protocol):
        def __call__(
            self,
            servers: Iterable[UpstreamMcpServer],
            *,
            workspace_path: Path | None,
        ) -> tuple[AgentProbeReport, ...]: ...


def default_validate_mcp(
    servers: Iterable[UpstreamMcpServer], *, strict: bool
) -> UpstreamValidationReport:
    return validate_upstream_mcp_servers(servers, strict=strict)


def default_probe_agent_transports(
    servers: Iterable[UpstreamMcpServer], *, workspace_path: Path | None
) -> tuple[AgentProbeReport, ...]:
    return probe_agent_transports(servers, workspace_path=workspace_path)


def effective_session_mcp_servers(
    workspace_root: Path,
) -> tuple[UpstreamMcpServer, ...]:
    effective_mcp = effective_session_mcp_plan_from_servers(
        transport_common_module.mcp_toml_as_upstreams(workspace_root),
        agent_upstream_servers=(
            *claude_transport_module.load_existing_claude_upstream_servers(workspace_root),
            *agy_transport_module.load_existing_agy_upstream_servers(workspace_root),
        ),
    )
    return effective_mcp.effective_servers


def validate_changed_mcp_servers(
    workspace_root: Path,
    validated: tuple[UpstreamMcpServer, ...],
    validate: Callable[[Path], int],
) -> int:
    if effective_session_mcp_servers(workspace_root) == validated:
        listed = get_tool_catalog(workspace_root)
        if all(server.name in listed for server in validated):
            return 0
    return validate(workspace_root)


def run_custom_mcp_validation(
    workspace_root: Path,
    validate_fn: _ValidateMcpFn,
    probe_fn: _ProbeTransportsFn,
) -> int:
    upstreams = effective_session_mcp_servers(workspace_root)
    if not upstreams:
        clear_tool_catalog(workspace_root)
        return 0

    logger.info("Checking {} MCP server(s): asking each one for its tools.", len(upstreams))
    strict = strict_mode_from_env()
    try:
        upstream_report = validate_fn(upstreams, strict=strict)
    except UpstreamValidationError as exc:
        clear_tool_catalog(workspace_root)
        logger.error("Session MCP server validation failed:\n{}", exc)
        return 1

    healthy_names = {r.name for r in upstream_report.servers if r.ok}
    healthy_servers = tuple(s for s in upstreams if s.name in healthy_names)
    if not healthy_servers:
        clear_tool_catalog(workspace_root)
        return 0

    probe_results = probe_fn(healthy_servers, workspace_path=workspace_root)
    failures = [p for p in probe_results if not p.ok]

    origin_by_name = {server.name: server.origin for server in healthy_servers}
    custom_failures = [p for p in failures if origin_by_name.get(p.server_name) == "custom"]
    agent_failures = [p for p in failures if origin_by_name.get(p.server_name) != "custom"]

    for failure in agent_failures:
        logger.warning(
            "Agent transport probe failed for agent-native MCP server (skipping; the "
            "agent runtime's MCP config is misconfigured): server={} transport={} error={}",
            failure.server_name,
            failure.transport,
            failure.error,
        )

    if custom_failures and strict:
        for failure in custom_failures:
            logger.error(
                "Agent transport probe failed: server={} transport={} error={}",
                failure.server_name,
                failure.transport,
                failure.error,
            )
        return 1
    for failure in custom_failures:
        logger.warning(
            "Agent transport probe failed (soft mode): server={} transport={} error={}",
            failure.server_name,
            failure.transport,
            failure.error,
        )

    agent_healthy = tuple(s for s in healthy_servers if s.origin != "custom")
    custom_healthy = tuple(s for s in healthy_servers if s.origin == "custom")
    catalog: dict[str, list[UpstreamTool]] = {}
    for server in agent_healthy:
        try:
            catalog.update(collect_tool_catalog((server,)))
        except (
            UpstreamCallError,
            UpstreamValidationError,
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
        ) as exc:
            logger.warning(
                "Failed to collect tool catalog for agent-native MCP server '{}' "
                "(skipping; the agent runtime's MCP config is misconfigured): {}",
                server.name,
                exc,
            )

    try:
        catalog.update(collect_tool_catalog(custom_healthy))
        cache_tool_catalog(workspace_root, catalog)
        for name in (name for name, tools in catalog.items() if not tools):
            logger.warning(
                "MCP server '{}' answered but offers no tools. Ralph Workflow passes on only tools, "
                "no resources or prompts, so agents get nothing from it. Check its settings or "
                "remove it. The next start asks again.",
                name,
            )
    except (
        UpstreamCallError,
        UpstreamValidationError,
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
    ) as exc:
        clear_tool_catalog(workspace_root)
        if strict:
            logger.error("Failed to cache upstream tool catalog: {}", exc)
            return 1
        logger.warning("Failed to cache upstream tool catalog (soft mode): {}", exc)
    return 0
