from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Final, cast

TURN_START_KIND: Final[str] = "step-start"
TURN_END_KIND: Final[str] = "turn-end"
_REASONS_TO_CONTINUE: Final[frozenset[object]] = frozenset({None, "tool-calls", "unknown"})


@dataclass(frozen=True)
class OpenCodeChildPart:
    child_session_id: str
    agent: str | None
    title: str
    part_id: str
    kind: str
    time_updated_ms: int


def _as_str_object_dict(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    return {key: item for key, item in value.items() if isinstance(key, str)}


def part_kind_from_data(data: str) -> str:
    try:
        decoded = cast("object", json.loads(data))
    except (TypeError, ValueError):
        return "part"
    payload = _as_str_object_dict(decoded)
    if payload is None:
        return "part"
    part_type = payload.get("type")
    if not isinstance(part_type, str) or not part_type:
        return "part"
    if part_type == "tool":
        tool = payload.get("tool")
        if isinstance(tool, str) and tool:
            return f"tool:{tool}"
    if part_type == "step-finish" and payload.get("reason") not in _REASONS_TO_CONTINUE:
        return TURN_END_KIND
    return part_type


def summarize_child_part(part: OpenCodeChildPart) -> str:
    label = f"[child:{part.agent}]" if part.agent else "[child]"
    if part.kind.startswith("tool:"):
        verb = f"tool_use:{part.kind[len('tool:') :]}"
    elif part.kind == "reasoning":
        verb = "thinking:"
    elif part.kind == "text":
        verb = "text:"
    else:
        verb = f"{part.kind}:"
    return f"{verb} {label} {part.title}".rstrip()


__all__ = [
    "TURN_END_KIND",
    "TURN_START_KIND",
    "OpenCodeChildPart",
    "part_kind_from_data",
    "summarize_child_part",
]
