from __future__ import annotations

from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import as_object_dict, as_object_list
from ralph.mcp.tools.client_tool_names import connected_client_prefix
from ralph.mcp.tools.names import (
    CALLER_MARK,
    PHASE_ENDING_TOOLS,
    RUNNING_SUBAGENTS_MARK,
    opencode_tool_name_prefix,
)
from ralph.mcp.tools.tool_content import ToolContent
from ralph.mcp.tools.tool_result import ToolResult

if TYPE_CHECKING:
    from collections.abc import Mapping

MAIN_AGENT: Final = "main"
SUBAGENT: Final = "subagent"

_ONLY_THE_MAIN_AGENT: Final = (
    "Only the main agent submits results and declares the task complete. You are a subagent, so "
    "nothing was changed. Do not call this tool again. End with your result as your final message "
    "to the agent that started you."
)


def running_subagents(arguments: dict[str, object]) -> tuple[str, ...]:
    running = arguments.pop(RUNNING_SUBAGENTS_MARK, None)
    if arguments.get(CALLER_MARK) != MAIN_AGENT or not isinstance(running, list):
        return ()
    return tuple(title for title in as_object_list(running) if isinstance(title, str))


class CallOrigin:
    def __init__(self) -> None:
        self._told_unknown = False

    def refusal(
        self, tool_name: str, arguments: dict[str, object], metadata: object
    ) -> ToolResult | None:
        caller = arguments.pop(CALLER_MARK, None)
        if tool_name not in PHASE_ENDING_TOOLS or caller == MAIN_AGENT:
            return None
        if caller == SUBAGENT:
            logger.info("MCP server: refused {} from a subagent", tool_name)
            return ToolResult(
                content=[ToolContent.text_content(_ONLY_THE_MAIN_AGENT)], is_error=True
            )
        self._tell_unknown_once(tool_name, metadata, was_marked=caller is not None)
        return None

    def _tell_unknown_once(self, tool_name: str, metadata: object, *, was_marked: bool) -> None:
        if self._told_unknown:
            return
        self._told_unknown = True
        logger.warning(
            "MCP server: accepted {} although the caller could not be determined, so a subagent "
            "could end this phase. {}Metadata fields in the call: {}",
            tool_name,
            _missing_plugin_note(was_marked=was_marked),
            _field_names(metadata),
        )


def _missing_plugin_note(*, was_marked: bool) -> str:
    if was_marked or connected_client_prefix() != opencode_tool_name_prefix():
        return ""
    return (
        "OpenCode did not load Ralph Workflow's caller plugin. Ralph Workflow adds it as soon as "
        "OpenCode has finished installing its own packages into its configuration folders. "
    )


def _field_names(metadata: object) -> str:
    fields: Mapping[str, object] = as_object_dict(metadata) if isinstance(metadata, dict) else {}
    return ", ".join(sorted(fields)) or "none"


__all__ = ["MAIN_AGENT", "SUBAGENT", "CallOrigin", "running_subagents"]
