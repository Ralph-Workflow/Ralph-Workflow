from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, cast

from ralph.agents.activity import AgentActivityKind, AgentActivitySignal

from ._completion_mixin import CompletionEnforcingStrategy
from ._helpers import (
    _classify_claude_json_object,
    _classify_claude_prefixed_line,
    _progress_report_signal,
)
from .generic_execution_strategy import GenericExecutionStrategy
from .working_children import WorkingChildren

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.process.child_liveness import ChildLivenessRegistry
    from ralph.process.monitor import SubagentPidSource


def _json_object(line: str) -> dict[str, object]:
    try:
        parsed = cast("object", json.loads(line, strict=False))
    except json.JSONDecodeError:
        return {}
    return cast("dict[str, object]", parsed) if isinstance(parsed, dict) else {}


def _answered_tool_use_ids(event: dict[str, object]) -> list[str]:
    message = event.get("message")
    if not isinstance(message, dict):
        return []
    content = cast("dict[str, object]", message).get("content")
    if not isinstance(content, list):
        return []
    ids: list[str] = []
    for block in cast("list[object]", content):
        if not isinstance(block, dict):
            continue
        fields = cast("dict[str, object]", block)
        tool_use_id = fields.get("tool_use_id")
        if fields.get("type") == "tool_result" and isinstance(tool_use_id, str):
            ids.append(tool_use_id)
    return ids


class ClaudeExecutionStrategy(CompletionEnforcingStrategy, GenericExecutionStrategy):
    def __init__(
        self,
        *,
        label_scope: str | None = None,
        registry: ChildLivenessRegistry | None = None,
        subagent_pid_source: SubagentPidSource | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            label_scope=label_scope, registry=registry, subagent_pid_source=subagent_pid_source
        )
        self._working_children = WorkingChildren(clock=clock)

    def _observe_children(self, line: str) -> None:
        if "tool_use_id" not in line:
            return
        event = _json_object(line)
        parent = event.get("parent_tool_use_id")
        if isinstance(parent, str) and parent:
            self._working_children.note_activity(parent)
            return
        for tool_use_id in _answered_tool_use_ids(event):
            self._working_children.note_end(tool_use_id)

    def record_native_child_progress(self, child_id: str) -> None:
        self._working_children.note_activity(child_id)

    def children_are_working(self) -> bool:
        return self._working_children.any_working()

    def seconds_since_child_progress(self) -> float | None:
        return self._working_children.seconds_since_activity()

    def classify_activity_line(self, line: str) -> AgentActivitySignal | None:
        stripped = line.strip()
        if not stripped:
            return None

        prefixed_signal = _classify_claude_prefixed_line(stripped)
        if prefixed_signal is not None:
            return prefixed_signal

        progress_signal = _progress_report_signal(line)
        if progress_signal is not None:
            return progress_signal

        try:
            parsed = cast("object", json.loads(stripped, strict=False))
        except json.JSONDecodeError:
            return AgentActivitySignal(AgentActivityKind.OUTPUT_LINE, raw=line)

        if not isinstance(parsed, dict):
            return AgentActivitySignal(AgentActivityKind.OUTPUT_LINE, raw=line)

        obj = cast("dict[str, object]", parsed)
        return _classify_claude_json_object(obj, line)
