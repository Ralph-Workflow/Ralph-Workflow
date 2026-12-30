from __future__ import annotations

import json
from typing import Final

_IMAGE_ERROR: Final[str] = "tool call failed for `ralph/read_media`: Unexpected response type"
_CODEX_MCP_CALLS_AND_OTHER_ITEMS: Final[tuple[tuple[str, int, str, str, str | None], ...]] = (
    ("started", 47, "read_media", "item-0", "in_progress"),
    ("completed", 47, "read_media", "item-0", "failed"),
    ("started", 48, "read_media", "item-1", "in_progress"),
    ("completed", 46, "tool_call", "exec", None),
    ("completed", 48, "read_media", "item-1", "failed"),
    ("started", 49, "read_media", "item-2", "in_progress"),
    ("completed", 49, "read_media", "item-2", "failed"),
    ("started", 50, "read_media", "item-3", "in_progress"),
    ("completed", 50, "read_media", "item-3", "failed"),
    ("started", 51, "read_media", "item-4", "in_progress"),
    ("completed", 51, "read_media", "item-4", "failed"),
    ("started", 52, "read_media", "item-5", "in_progress"),
    ("completed", 52, "read_media", "item-5", "failed"),
    ("started", 53, "read_media", "item-6", "in_progress"),
    ("completed", 53, "read_media", "item-6", "failed"),
    ("started", 54, "read_media", "item-7", "in_progress"),
    ("completed", 54, "read_media", "item-7", "failed"),
    ("started", 55, "read_media", "item-8", "in_progress"),
    ("completed", 55, "read_media", "item-8", "failed"),
    ("started", 56, "read_media", "item-9", "in_progress"),
    ("completed", 56, "read_media", "item-9", "failed"),
    ("started", 57, "read_media", "item-10", "in_progress"),
    ("completed", 57, "read_media", "item-10", "failed"),
    ("started", 58, "read_media", "item-11", "in_progress"),
    ("completed", 58, "read_media", "item-11", "failed"),
    ("started", 59, "read_media", "item-12", "in_progress"),
    ("completed", 59, "read_media", "item-12", "failed"),
    ("started", 60, "read_media", "item-13", "in_progress"),
    ("completed", 60, "read_media", "item-13", "failed"),
    ("started", 61, "read_media", "item-14", "in_progress"),
    ("completed", 61, "read_media", "item-14", "failed"),
    ("started", 62, "read_media", "item-15", "in_progress"),
    ("completed", 62, "read_media", "item-15", "failed"),
    ("started", 63, "read_media", "item-16", "in_progress"),
    ("completed", 63, "read_media", "item-16", "failed"),
    ("started", 64, "read_media", "item-17", "in_progress"),
    ("completed", 64, "read_media", "item-17", "failed"),
    ("started", 65, "read_media", "item-18", "in_progress"),
    ("completed", 65, "read_media", "item-18", "failed"),
    ("started", 66, "read_media", "item-19", "in_progress"),
    ("completed", 66, "read_media", "item-19", "failed"),
    ("started", 67, "read_media", "item-20", "in_progress"),
    ("completed", 67, "read_media", "item-20", "failed"),
    ("started", 68, "read_media", "item-21", "in_progress"),
    ("completed", 68, "read_media", "item-21", "failed"),
    ("started", 69, "read_media", "item-22", "in_progress"),
    ("completed", 69, "read_media", "item-22", "failed"),
    ("started", 70, "read_media", "item-23", "in_progress"),
    ("completed", 70, "read_media", "item-23", "failed"),
    ("started", 71, "read_media", "item-24", "in_progress"),
    ("completed", 71, "read_media", "item-24", "failed"),
    ("started", 72, "read_media", "item-25", "in_progress"),
    ("started", 73, "sub_agent_activity", "completed", None),
    ("completed", 73, "sub_agent_activity", "completed", None),
    ("completed", 72, "read_media", "item-25", "failed"),
    ("started", 74, "read_media", "item-26", "in_progress"),
    ("completed", 74, "read_media", "item-26", "failed"),
    ("started", 75, "read_media", "item-27", "in_progress"),
    ("completed", 75, "read_media", "item-27", "failed"),
    ("started", 76, "read_media", "item-28", "in_progress"),
    ("completed", 76, "read_media", "item-28", "failed"),
    ("started", 77, "read_media", "item-29", "in_progress"),
    ("completed", 77, "read_media", "item-29", "failed"),
    ("started", 78, "read_media", "item-30", "in_progress"),
    ("completed", 78, "read_media", "item-30", "failed"),
    ("started", 79, "read_media", "item-31", "in_progress"),
    ("completed", 79, "read_media", "item-31", "failed"),
    ("started", 80, "read_media", "item-32", "in_progress"),
    ("completed", 80, "read_media", "item-32", "failed"),
    ("started", 81, "read_media", "item-33", "in_progress"),
    ("completed", 81, "read_media", "item-33", "failed"),
    ("started", 82, "read_media", "item-34", "in_progress"),
    ("completed", 82, "read_media", "item-34", "failed"),
    ("completed", 83, "tool_call", "wait", None),
    ("completed", 84, "tool_call", "wait", None),
    ("completed", 85, "tool_call", "wait", None),
    ("started", 86, "sub_agent_activity", "completed", None),
    ("completed", 86, "sub_agent_activity", "completed", None),
    ("started", 87, "tool_call", "exec", None),
    ("started", 88, "exec", "item-35", "in_progress"),
    ("completed", 87, "tool_call", "exec", None),
    ("completed", 89, "tool_call", "wait", None),
    ("completed", 90, "tool_call", "wait", None),
    ("completed", 37, "exec", "item-36", "completed"),
    ("started", 91, "tool_call", "exec", None),
    ("started", 92, "exec", "item-37", "in_progress"),
    ("completed", 91, "tool_call", "exec", None),
    ("completed", 92, "exec", "item-37", "completed"),
    ("started", 93, "exec", "item-38", "in_progress"),
    ("completed", 93, "exec", "item-38", "completed"),
    ("started", 94, "exec", "item-39", "in_progress"),
    ("completed", 95, "tool_call", "wait", None),
    ("completed", 96, "tool_call", "wait", None),
    ("started", 97, "tool_call", "exec", None),
    ("started", 98, "exec_wait", "item-40", "in_progress"),
    ("completed", 97, "tool_call", "exec", None),
    ("completed", 99, "tool_call", "wait", None),
    ("completed", 98, "exec_wait", "item-40", "completed"),
    ("started", 100, "tool_call", "exec", None),
    ("started", 101, "exec", "item-41", "in_progress"),
)
_OPENCODE_INVALID_CALL_ERRORS: Final[tuple[str, ...]] = (
    '{"command": "echo hello"}.\nError message: JSON Parse error: Unexpected identifier "echo"',
    '{"command": pwd}.\nError message: JSON Parse error: Unexpected identifier "pwd"',
    '{"command": pwd}.\nError message: JSON Parse error: Unexpected identifier "pwd"}',
    '{"command": "/bin/pwd"}.\nError message: JSON Parse error: Unexpected identifier "/bin/pwd"}',
    '{"command": "/bin/echo hi"}.\nError message: JSON Parse error: Unexpected identifier "/bin/echo"}',
    '{"command": "/bin/echo hi"}.\nError message: JSON Parse error: Unexpected identifier "/bin/echo"}',
    '{"command": "/bin/echo hi"}.\nError message: JSON Parse error: Unexpected identifier "/bin/echo"}',
    '{"command": "/bin/echo hi"}.\nError message: JSON Parse error: Unexpected identifier "/bin/echo"}',
    '{"command": "/bin/echo hi"}.\nError message: JSON Parse error: Unexpected identifier "/bin/echo"}',
    '{"command": "/bin/echo hi"}.\nError message: JSON Parse error: Unexpected identifier "/bin/echo"}',
)


def codex_failed_image_batch() -> list[str]:
    lines: list[str] = []
    for event, number, name, detail, status in _CODEX_MCP_CALLS_AND_OTHER_ITEMS:
        item: dict[str, object] = {"id": f"item_{number}"}
        if status is None:
            key = "kind" if name == "sub_agent_activity" else "tool"
            item |= {"type": name, key: detail}
        else:
            item |= {
                "type": "mcp_tool_call",
                "tool": name,
                "arguments": {"path": detail},
                "status": status,
            }
        if status == "failed":
            item["error"] = {"message": _IMAGE_ERROR}
        lines.append(json.dumps({"type": f"item.{event}", "item": item}))
    return lines


def opencode_invalid_call_loop() -> list[str]:
    return [
        json.dumps(
            {
                "type": "tool_use",
                "part": {
                    "type": "tool",
                    "tool": "invalid",
                    "callID": f"call_{index}",
                    "state": {
                        "status": "completed",
                        "input": {
                            "tool": "ralph_exec",
                            "error": "Invalid input for tool ralph_exec: JSON parsing failed: "
                            f"Text: {rejected}",
                        },
                        "output": "invalid arguments",
                    },
                },
            }
        )
        for index, rejected in enumerate(_OPENCODE_INVALID_CALL_ERRORS)
    ]
