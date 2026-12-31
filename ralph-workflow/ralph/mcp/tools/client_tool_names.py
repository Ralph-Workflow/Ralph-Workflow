from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, Final

from ralph.checked_accessors import as_object_dict, as_object_list
from ralph.config.enums import AgentTransport
from ralph.mcp.tools.names import (
    RalphToolName,
    claude_tool_name_prefix,
    opencode_tool_name_prefix,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

TOOL_NAME_PREFIX_ENV: Final[str] = "RALPH_MCP_TOOL_NAME_PREFIX"
TOOL_NAME_PREFIX_PLACEHOLDER: Final[str] = "<ralph-tool-name-prefix>"

_CLAUDE_STYLE_TRANSPORTS: Final[tuple[AgentTransport, ...]] = (
    AgentTransport.CLAUDE,
    AgentTransport.CLAUDE_INTERACTIVE,
    AgentTransport.CODEX,
    AgentTransport.CURSOR,
    AgentTransport.KIMI,
)
_PREFIXES: Final[str] = "|".join(
    re.escape(prefix) for prefix in (claude_tool_name_prefix(), opencode_tool_name_prefix())
)
_NAMES: Final[tuple[str, ...]] = tuple(
    sorted((tool.value for tool in RalphToolName), key=len, reverse=True)
)
_DISTINCT_NAMES: Final[str] = "|".join(name for name in _NAMES if "_" in name)
_QUOTED_WORDS: Final[str] = "|".join(name for name in _NAMES if "_" not in name)
_MENTION: Final[re.Pattern[str]] = re.compile(
    rf"(?<![\w./-])(?:{_PREFIXES})?({_DISTINCT_NAMES})(?![\w/-]|\.\w)"
    rf"|(?<=`)(?:{_PREFIXES})?({_QUOTED_WORDS})(?=`)"
)


def tool_name_prefix_for_transport(transport: AgentTransport | None) -> str:
    if transport in _CLAUDE_STYLE_TRANSPORTS:
        return claude_tool_name_prefix()
    if transport == AgentTransport.OPENCODE:
        return opencode_tool_name_prefix()
    return ""


def name_tools_with_prefix(text: str, tool_name_prefix: str) -> str:
    def client_name(mention: re.Match[str]) -> str:
        name: str | None = mention.group(mention.lastindex or 0)
        return f"{tool_name_prefix}{name}"

    return _MENTION.sub(client_name, text)


def name_tools_for_transport(text: str, transport: AgentTransport | None) -> str:
    return name_tools_with_prefix(text, tool_name_prefix_for_transport(transport))


def fill_tool_name_prefix(text: str, tool_name_prefix: str) -> str:
    return text.replace(TOOL_NAME_PREFIX_PLACEHOLDER, tool_name_prefix)


def connected_client_prefix(env: Mapping[str, str] = os.environ) -> str:
    return env.get(TOOL_NAME_PREFIX_ENV, "")


def client_tool_name(tool: RalphToolName) -> str:
    return tool.with_prefix(tool_name_prefix=connected_client_prefix())


def name_tools_for_connected_client(text: str, env: Mapping[str, str] = os.environ) -> str:
    tool_name_prefix = connected_client_prefix(env)
    return name_tools_with_prefix(text, tool_name_prefix) if tool_name_prefix else text


def name_tools_in_schema_for_connected_client(schema: dict[str, object]) -> dict[str, object]:
    return {
        key: name_tools_for_connected_client(value)
        if key == "description" and isinstance(value, str)
        else _named_schema_part(value)
        for key, value in schema.items()
    }


def _named_schema_part(part: object) -> object:
    if isinstance(part, dict):
        return name_tools_in_schema_for_connected_client(as_object_dict(part))
    if isinstance(part, list):
        return [_named_schema_part(item) for item in as_object_list(part)]
    return part


__all__ = [
    "TOOL_NAME_PREFIX_ENV",
    "TOOL_NAME_PREFIX_PLACEHOLDER",
    "client_tool_name",
    "connected_client_prefix",
    "fill_tool_name_prefix",
    "name_tools_for_connected_client",
    "name_tools_for_transport",
    "name_tools_in_schema_for_connected_client",
    "name_tools_with_prefix",
    "tool_name_prefix_for_transport",
]
