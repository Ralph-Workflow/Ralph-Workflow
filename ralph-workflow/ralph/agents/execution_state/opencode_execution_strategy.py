from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, cast

from ralph.agents.activity import AgentActivityKind
from ralph.mcp.server._activity_sink import (
    get_subagent_sink as _has_subagent_sink,
)
from ralph.mcp.server._activity_sink import (
    invoke_subagent_sink as _invoke_subagent_sink,
)
from ralph.process.child_liveness import classify_child_snapshot

from ._base import BaseExecutionStrategy
from ._helpers import (
    _AGENT_LABEL_PREFIX,
    _classify_generic_child_signal,
    _classify_opencode_child_signal,
    _error_output_signal,
    _evidence_precedence,
    _non_blank_output_signal,
    _opencode_ended_task_session_id,
    _opencode_step_frame_signal,
    _os_descendant_state,
    _probe_check_quiet,
    _progress_report_signal,
    _route_opencode_line_to_registry,
    parse_opencode_child_id,
)
from .agent_execution_state import AgentExecutionState
from .working_children import WorkingChildren

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.agents.activity import AgentActivitySignal
    from ralph.agents.completion_signals import CompletionSignals
    from ralph.process.child_liveness import ChildLivenessRegistry
    from ralph.process.liveness import LivenessProbe

    from ._live_descendant_handle import LiveDescendantHandle


def _tool_call_state(envelope: dict[str, object]) -> dict[str, object]:
    part = envelope.get("part")
    state = cast("dict[str, object]", part).get("state") if isinstance(part, dict) else None
    return cast("dict[str, object]", state) if isinstance(state, dict) else {}


def _tool_call_was_aborted(envelope: dict[str, object]) -> bool:
    metadata = _tool_call_state(envelope).get("metadata")
    return (
        isinstance(metadata, dict)
        and cast("dict[str, object]", metadata).get("interrupted") is True
    )


def _step_frame_message_id(envelope: dict[str, object]) -> str | None:
    part = envelope.get("part")
    if not isinstance(part, dict):
        return None
    message_id = cast("dict[str, object]", part).get("messageID")
    if isinstance(message_id, str) and message_id:
        return message_id
    return None


class OpenCodeExecutionStrategy(BaseExecutionStrategy):
    def __init__(
        self,
        *,
        label_scope: str | None = None,
        registry: ChildLivenessRegistry | None = None,
        subagent_activity_sink: Callable[[str], None] | None = None,
        **_kwargs: object,
    ) -> None:
        self._label_scope = label_scope
        self._registry = registry
        self._subagent_activity_sink = subagent_activity_sink
        self._scoped_records_seen = False
        self._working_children = WorkingChildren()
        self._children_in_a_turn = WorkingChildren()
        self._native_children: set[str] = set()
        self._children_not_ended: set[str] = set()
        self._open_step_messages: set[str] = set()
        self._anonymous_open_steps = 0
        self._steps_with_content: set[str | None] = set()
        self._finished_answers = 0
        self._provider_has_answered = False

    def _active_label_prefix(self) -> str | None:
        if self._label_scope is None:
            return None
        return f"{_AGENT_LABEL_PREFIX}{self._label_scope}:"

    def classify_activity_line(self, line: str) -> AgentActivitySignal | None:
        signal = _classify_opencode_child_signal(line)
        if signal is not None:
            return signal
        error_signal = _error_output_signal(line)
        if error_signal is not None:
            return error_signal
        frame_signal = _opencode_step_frame_signal(line)
        if frame_signal is not None:
            return frame_signal
        progress_signal = _progress_report_signal(line)
        if progress_signal is not None:
            return progress_signal
        return _non_blank_output_signal(line)

    def observe_line(self, line: str) -> None:
        self._update_open_step_liveness(line)
        self._observe_children(line)
        registry = cast("ChildLivenessRegistry | None", getattr(self, "_registry", None))
        child_id: str | None = parse_opencode_child_id(line)
        if self._subagent_activity_sink is not None or _has_subagent_sink():
            signal = _classify_opencode_child_signal(line)
            if signal is None:
                signal = _classify_generic_child_signal(line)
            if signal is not None and signal.kind in (
                AgentActivityKind.CHILD_PROGRESS,
                AgentActivityKind.CHILD_HEARTBEAT,
            ):
                if _classify_opencode_child_signal(line) is not None:
                    if child_id is not None:
                        if self._subagent_activity_sink is not None:
                            with contextlib.suppress(Exception):
                                self._subagent_activity_sink(line)
                        else:
                            _invoke_subagent_sink(line)
                elif self._subagent_activity_sink is not None:
                    with contextlib.suppress(Exception):
                        self._subagent_activity_sink(line)
                else:
                    _invoke_subagent_sink(line)
        if registry is None:
            return
        prefix = self._active_label_prefix() or ""
        _route_opencode_line_to_registry(line, registry, prefix)
        if registry.has_records(prefix):
            self._scoped_records_seen = True

    def _observe_children(self, line: str) -> None:
        ended_session_id = _opencode_ended_task_session_id(line)
        if ended_session_id is not None:
            self._working_children.note_end(ended_session_id)
            self._children_in_a_turn.note_end(ended_session_id)
            self._children_not_ended.discard(ended_session_id)

    def children_are_working(self) -> bool:
        return self._working_children.any_working()

    def working_child_count(self) -> int:
        return self._children_in_a_turn.working_count()

    def record_native_child_progress(self, child_id: str) -> None:
        self._working_children.note_activity(child_id)
        self._children_in_a_turn.note_activity(child_id)
        self._native_children.add(child_id)
        self._children_not_ended.add(child_id)
        registry = self._registry
        if registry is None:
            return
        prefix = self._active_label_prefix() or ""
        if not registry.has_child(child_id):
            registry.register_child(child_id, prefix, phase="running")
        registry.record_progress(child_id, phase="running")
        self._scoped_records_seen = True

    def record_native_child_end(self, child_id: str) -> None:
        self._children_in_a_turn.note_end(child_id)
        self._children_not_ended.discard(child_id)

    @property
    def open_step_count(self) -> int:
        return len(self._open_step_messages) + self._anonymous_open_steps

    def provider_has_answered(self) -> bool:
        return self._provider_has_answered

    def provider_is_answering(self) -> bool:
        return self.open_step_count > 0

    def step_is_open(self) -> bool:
        return self.open_step_count > 0 and not self._children_not_ended

    def finished_answer_count(self) -> int:
        return self._finished_answers

    def observe_stream_end(self) -> None:
        self._open_step_messages.clear()
        self._anonymous_open_steps = 0

    def _update_open_step_liveness(self, line: str) -> None:
        try:
            decoded = cast("object", json.loads(line))
        except json.JSONDecodeError:
            return
        if not isinstance(decoded, dict):
            return
        envelope = cast("dict[str, object]", decoded)
        event_type = envelope.get("type")
        message_id = _step_frame_message_id(envelope)
        self._count_finished_answers(envelope, message_id)
        if event_type not in {"step_start", "step_finish"}:
            return
        if event_type == "step_start":
            self._provider_has_answered = True
            if message_id is None:
                self._anonymous_open_steps += 1
            else:
                self._open_step_messages.add(message_id)
        elif message_id is None:
            self._anonymous_open_steps = max(0, self._anonymous_open_steps - 1)
        else:
            self._open_step_messages.discard(message_id)

    def _count_finished_answers(self, envelope: dict[str, object], message_id: str | None) -> None:
        event_type = envelope.get("type")
        if event_type == "step_start":
            self._steps_with_content.discard(message_id)
        elif event_type == "text":
            self._steps_with_content.add(message_id)
        elif event_type == "tool_use" and not _tool_call_was_aborted(envelope):
            self._steps_with_content.add(message_id)
            if _tool_call_state(envelope).get("status") == "completed":
                self._finished_answers += 1
        elif event_type == "step_finish" and message_id in self._steps_with_content:
            self._steps_with_content.discard(message_id)
            self._finished_answers += 1

    def classify_quiet(
        self,
        handle: LiveDescendantHandle,
        liveness_probe: LivenessProbe,
    ) -> AgentExecutionState:
        if self.open_step_count > 0:
            return AgentExecutionState.WAITING_ON_CHILD
        prefix = self._active_label_prefix()
        probe_prefix = prefix if prefix is not None else ""

        scoped_child_evidence_stale = False

        registry = cast("ChildLivenessRegistry | None", getattr(self, "_registry", None))
        if registry is not None:
            had_scoped_records = registry.has_records(probe_prefix)
            if had_scoped_records:
                self._scoped_records_seen = True
            if registry.has_active_phase(probe_prefix, "running"):
                running_snapshot = registry.snapshot(probe_prefix)
                running_verdict = classify_child_snapshot(running_snapshot)
                if running_verdict.deferral_allowed:
                    return AgentExecutionState.WAITING_ON_CHILD
            with contextlib.suppress(OSError, RuntimeError, ValueError, AttributeError):
                reg_snap = registry.snapshot(probe_prefix)
                verdict = classify_child_snapshot(reg_snap)
                if verdict.all_children_terminal or (
                    not verdict.deferral_allowed and had_scoped_records
                ):
                    return AgentExecutionState.ACTIVE
                if verdict.deferral_allowed:
                    return AgentExecutionState.WAITING_ON_CHILD

        probe_state, probe_stale = _probe_check_quiet(liveness_probe, probe_prefix)
        if probe_state is not None:
            return probe_state
        scoped_child_evidence_stale = scoped_child_evidence_stale or probe_stale

        return (
            AgentExecutionState.ACTIVE
            if scoped_child_evidence_stale or self._scoped_records_seen
            else _os_descendant_state(handle, AgentExecutionState.ACTIVE)
        )

    def _end_native_children(self, registry: ChildLivenessRegistry) -> None:
        for child_id in self._native_children:
            registry.record_terminal_ack(child_id, terminal_state="ended_with_parent")

    def classify_exit(
        self,
        handle: LiveDescendantHandle,
        completion_signals: CompletionSignals,
        liveness_probe: LivenessProbe | None = None,
    ) -> AgentExecutionState:
        registry = cast("ChildLivenessRegistry | None", getattr(self, "_registry", None))
        if registry is not None:
            self._end_native_children(registry)
        label_prefix = self._active_label_prefix()
        state = _evidence_precedence(
            handle,
            completion_signals,
            liveness_probe,
            label_prefix,
            registry=registry,
            scoped_evidence_seen=self._scoped_records_seen,
        )
        if self._native_children and state == AgentExecutionState.RESUMABLE_CONTINUE:
            return _os_descendant_state(handle, state)
        return state

    def supports_session_continuation(self) -> bool:
        return True

    def supports_completion_enforcement(self) -> bool:
        return False
