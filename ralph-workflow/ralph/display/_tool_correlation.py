from __future__ import annotations

SUBAGENT_LAUNCHED_KEY = "subagent_launched"
CALLED_TOOL_KEY = "called_tool"


def only_launched_a_subagent(metadata: dict[str, object]) -> bool:
    return metadata.get(SUBAGENT_LAUNCHED_KEY) is True


def tool_call_id(metadata: dict[str, object]) -> str | None:
    for key in ("tool_call_id", "toolCallId", "tool_use_id"):
        value = metadata.get(key)
        if isinstance(value, str) and value:
            return value
    tool_call = metadata.get("toolCall")
    if isinstance(tool_call, dict):
        value = tool_call.get("id")
        if isinstance(value, str) and value:
            return value
    if metadata.get("type") == "toolCall":
        value = metadata.get("id")
        if isinstance(value, str) and value:
            return value
    return None
