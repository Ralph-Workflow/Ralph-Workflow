from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from ralph.agents.activity import AgentActivityKind, AgentActivitySignal
from ralph.agents.parsers.claude_interactive import ClaudeInteractiveTranscriptParser

from .agent_execution_state import AgentExecutionState
from .claude_execution_strategy import ClaudeExecutionStrategy
from .working_children import WorkingChildren

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.agents.parsers.interactive_transcript_event import InteractiveTranscriptEvent
    from ralph.process.liveness import LivenessProbe

    from ._live_descendant_handle import LiveDescendantHandle


def _interactive_tool_use_raw(event: InteractiveTranscriptEvent) -> str:
    metadata = event.metadata or {}
    tool_name = metadata.get("tool")
    if not isinstance(tool_name, str) or not tool_name:
        return event.text
    tool_input = metadata.get("input")
    payload: dict[str, object] = {
        "type": "tool_use",
        "name": tool_name,
        "input": tool_input if isinstance(tool_input, dict) else {},
    }
    return json.dumps(payload, sort_keys=True, default=str)


class ClaudeInteractiveExecutionStrategy(ClaudeExecutionStrategy):
    def __init__(self, *, clock: Callable[[], float] = time.monotonic, **kwargs: object) -> None:
        del kwargs
        self._working_children = WorkingChildren(clock=clock)
        self._transcript_parser = ClaudeInteractiveTranscriptParser()

    def classify_activity_line(self, line: str) -> AgentActivitySignal | None:
        events = self._transcript_parser.feed(line)
        if events:
            tool_result_event = None
            lifecycle_event = None
            thinking_event = None
            output_event = None
            for event in events:
                if event.kind == "tool_use":
                    return AgentActivitySignal(
                        AgentActivityKind.TOOL_USE,
                        raw=_interactive_tool_use_raw(event),
                    )
                if event.kind in {"lifecycle", "session"} and lifecycle_event is None:
                    lifecycle_event = event
                    continue
                if event.kind == "tool_result" and tool_result_event is None:
                    tool_result_event = event
                    continue
                if event.kind == "thinking" and thinking_event is None:
                    thinking_event = event
                    continue
                if output_event is None:
                    output_event = event
            if lifecycle_event is not None:
                return AgentActivitySignal(AgentActivityKind.LIFECYCLE, raw=lifecycle_event.text)
            if tool_result_event is not None:
                return AgentActivitySignal(
                    AgentActivityKind.TOOL_RESULT,
                    raw=tool_result_event.text,
                )
            priority_event = output_event or thinking_event
            if priority_event is not None:
                return AgentActivitySignal(AgentActivityKind.OUTPUT_LINE, raw=priority_event.text)
        if self._transcript_parser._current_content_mode == "thinking":
            return None
        return super().classify_activity_line(line)

    def classify_quiet(
        self,
        handle: LiveDescendantHandle,
        liveness_probe: LivenessProbe,
    ) -> AgentExecutionState:
        del handle, liveness_probe
        return AgentExecutionState.ACTIVE

    def supports_session_continuation(self) -> bool:
        return True
