from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def _child(parent: Mapping[str, object], *keys: str) -> dict[str, object]:
    for key in keys:
        value = parent.get(key)
        if isinstance(value, dict):
            return cast("dict[str, object]", value)
    return {}


def _agy_dispatched(frame: Mapping[str, object]) -> bool:
    return _child(frame, "step_update").get("step_type") == "subagent"


def _claude_launched_async(frame: Mapping[str, object]) -> bool:
    return _child(frame, "tool_use_result", "toolUseResult").get("status") == "async_launched"


def _opencode_task_still_runs(frame: Mapping[str, object]) -> bool:
    part = _child(frame, "part")
    if part.get("tool") != "task":
        return False
    first_line = str(_child(part, "state").get("output", "")).partition("\n")[0]
    return first_line.startswith("<task ") and 'state="running"' in first_line


def _pi_started_async(frame: Mapping[str, object]) -> bool:
    details = _child(_child(frame, "result"), "details")
    return frame.get("toolName") == "subagent" and bool(details.get("asyncId"))


_LAUNCHES: Final[tuple[Callable[[Mapping[str, object]], bool], ...]] = (
    _agy_dispatched,
    _claude_launched_async,
    _opencode_task_still_runs,
    _pi_started_async,
)


def only_launches_a_subagent(frame: Mapping[str, object]) -> bool:
    return any(launches(frame) for launches in _LAUNCHES)


__all__ = ["only_launches_a_subagent"]
