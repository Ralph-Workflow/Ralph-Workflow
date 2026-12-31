from __future__ import annotations

import contextlib
from collections import deque
from typing import TYPE_CHECKING, ClassVar, cast

from ralph.agents.answer_cut_off import cut_off_in_step

from ._failed_call_reason import failed_call_reason
from ._ndjson_base import NdjsonParserBase
from .agent_output_line import AgentOutputLine
from .base import extract_error_message, stringify_text_blocks
from .content_channel import ContentChannel
from .text_accumulator import TextAccumulator

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ralph.agents.idle_watchdog import SubagentPidRegistry


def _as_failed_call_of_the_named_tool(part: dict[str, object]) -> dict[str, object]:
    state = part.get("state")
    if part.get("tool") != "invalid" or not isinstance(state, dict):
        return part
    arguments = state.get("input")
    if not isinstance(arguments, dict):
        return part
    tool, error = arguments.get("tool"), arguments.get("error")
    if not isinstance(tool, str) or not tool or not isinstance(error, str) or not error:
        return part
    failed_state: dict[str, object] = dict(state)
    failed_state.update(status="error", error=error)
    return {**part, "tool": tool, "state": failed_state}


class _OpenCodeDispatch:
    def __init__(self, owner: OpenCodeParser) -> None:
        self._owner = owner

    @staticmethod
    def _canonical_tool_name(raw_tool_name: str) -> str:
        if raw_tool_name.startswith("ralph_"):
            return raw_tool_name[len("ralph_") :]
        return raw_tool_name

    def dispatch(self, obj: dict[str, object], stripped: str) -> Iterator[AgentOutputLine]:
        event_type = str(obj.get("type", "unknown"))

        if event_type == "step_start":
            step_id = str(obj.get("id", ""))
            if step_id:
                self._owner._current_part_id = step_id
            return
        if event_type == "step_finish":
            current = self._owner._current_part_id
            accumulators = self._owner._accumulators
            if current and current in accumulators:
                yield from self._flush_accumulator(current)
            self._owner._current_part_id = None
            return
        if event_type == "done":
            yield from self._owner.flush_accumulators()
            self._owner._current_part_id = None
            yield AgentOutputLine(type="stop", raw=stripped, metadata=obj)
            return

        part_obj = obj.get("part")
        part: dict[str, object] = {}
        if isinstance(part_obj, dict):
            part = cast("dict[str, object]", part_obj)

        handler_map = {
            "stream": self._parse_stream,
            "text": self._parse_text,
            "error": self._parse_error,
            "tool_use": self._parse_tool_use,
            "tool_result": self._parse_tool_result,
        }

        handler = handler_map.get(event_type)
        if handler:
            yield from handler(obj, part, stripped)
            return

        yield AgentOutputLine(type=event_type, raw=stripped, metadata=obj)

    def _flush_accumulator(self, key: str) -> Iterator[AgentOutputLine]:
        accumulators = self._owner._accumulators
        if key not in accumulators:
            return
        acc = accumulators.pop(key)
        yield from acc.flush(kind="text")

    def _parse_stream(
        self,
        obj: dict[str, object],
        _part: dict[str, object],
        raw: str,
    ) -> Iterator[AgentOutputLine]:
        content = obj.get("content", "")
        if not isinstance(content, str) or not content:
            return

        part_id = self._owner._current_part_id
        if part_id is None:
            yield AgentOutputLine(type="text", content=content, raw=raw)
            return

        key = part_id
        accumulators = self._owner._accumulators
        if key not in accumulators:
            accumulators[key] = TextAccumulator()
        yield from accumulators[key].accumulate(
            content, raw, kind="text", keep_current_when_empty=True
        )

    def _parse_text(
        self,
        obj: dict[str, object],
        part: dict[str, object],
        raw: str,
    ) -> Iterator[AgentOutputLine]:
        part_text = part.get("text")
        if isinstance(part_text, str) and part_text:
            yield AgentOutputLine(type="text", content=part_text, raw=raw, metadata=obj)
            return

        content = obj.get("content", "")
        if isinstance(content, str) and content:
            yield AgentOutputLine(type="text", content=content, raw=raw, metadata=obj)
            return

        yield AgentOutputLine(type="text", raw=raw, metadata=obj)

    def _parse_error(
        self,
        obj: dict[str, object],
        _part: dict[str, object],
        raw: str,
    ) -> Iterator[AgentOutputLine]:
        error_msg = extract_error_message(obj)
        yield AgentOutputLine(type="error", content=error_msg, raw=raw, metadata=obj)

    def _parse_tool_use(
        self,
        obj: dict[str, object],
        part: dict[str, object],
        raw: str,
    ) -> Iterator[AgentOutputLine]:
        part = _as_failed_call_of_the_named_tool(part)
        raw_tool_name = str(part.get("tool", obj.get("tool", "unknown")))
        canonical_tool_name = self._canonical_tool_name(raw_tool_name)
        state_obj = part.get("state")
        metadata = self._tool_metadata(obj, part)

        if not isinstance(state_obj, dict):
            yield AgentOutputLine(
                type="tool_use", content=canonical_tool_name, raw=raw, metadata=metadata
            )
            return

        status = str(state_obj.get("status", ""))
        if status == "completed":
            if not self._owner._tool_call_was_dispatched(part):
                yield AgentOutputLine(
                    type="tool_use",
                    content=canonical_tool_name,
                    raw=raw,
                    metadata=metadata,
                )
            self._owner._finish_tool_call(part)
            output = state_obj.get("output", "")
            yield AgentOutputLine(
                type="tool_result",
                content=stringify_text_blocks(output),
                raw=raw,
                metadata=metadata,
            )
            return

        if status == "error":
            if not self._owner._tool_call_was_dispatched(part):
                yield AgentOutputLine(
                    type="tool_use",
                    content=canonical_tool_name,
                    raw=raw,
                    metadata=metadata,
                )
            self._owner._finish_tool_call(part)
            err = failed_call_reason(state_obj.get("error"), state_obj.get("output"))
            yield AgentOutputLine(
                type="error",
                content=err,
                raw=raw,
                metadata=metadata,
                channel=ContentChannel.TOOL_RESULT,
            )
            return

        self._owner._record_tool_dispatch(part)
        yield AgentOutputLine(
            type="tool_use", content=canonical_tool_name, raw=raw, metadata=metadata
        )

    def _parse_tool_result(
        self,
        obj: dict[str, object],
        part: dict[str, object],
        raw: str,
    ) -> Iterator[AgentOutputLine]:
        metadata = self._tool_metadata(obj, part)
        if "result" in obj:
            result = stringify_text_blocks(obj.get("result", ""))
        else:
            state_obj = part.get("state")
            result = (
                stringify_text_blocks(state_obj.get("output", ""))
                if isinstance(state_obj, dict)
                else ""
            )
        yield AgentOutputLine(type="tool_result", content=result, raw=raw, metadata=metadata)

    def _tool_metadata(
        self,
        obj: dict[str, object],
        part: dict[str, object],
    ) -> dict[str, object]:
        metadata = dict(obj)
        raw_tool_name = part.get("tool", obj.get("tool"))
        if isinstance(raw_tool_name, str) and raw_tool_name:
            tool_name = self._canonical_tool_name(raw_tool_name)
            metadata["tool"] = tool_name
            metadata["tool_raw"] = raw_tool_name

        call_id = self._owner._tool_call_id(part)
        if call_id is not None:
            metadata["call_id"] = call_id

        input_obj = part.get("input")
        if isinstance(input_obj, dict):
            metadata["input"] = input_obj
            return metadata

        state_obj = part.get("state")
        if isinstance(state_obj, dict):
            nested_input = state_obj.get("input")
            if isinstance(nested_input, dict):
                metadata["input"] = nested_input

        return metadata


class OpenCodeParser(NdjsonParserBase):
    _STOP_EVENT_TYPES: ClassVar[frozenset[str]] = frozenset({"step_start", "step_finish", "done"})

    def __init__(
        self,
        subagent_pid_registry: SubagentPidRegistry | None = None,
        subagent_source_label: str | None = None,
    ) -> None:
        super().__init__()
        self._subagent_pid_registry = subagent_pid_registry
        self._subagent_source_label = subagent_source_label
        self._accumulators: dict[str, TextAccumulator] = {}
        self._dispatched_tool_call_ids: deque[str] = deque(maxlen=256)
        self._current_part_id: str | None = None
        self._stream_counter = 0
        self._dispatcher = _OpenCodeDispatch(self)

    def _flush_before_error(
        self,
        _obj: dict[str, object],
        _raw: str,
    ) -> Iterator[AgentOutputLine]:
        yield from self.flush_accumulators()
        self._current_part_id = None

    def _handle_lifecycle_event(
        self,
        obj: dict[str, object],
        event_type: str,
    ) -> Iterator[AgentOutputLine] | None:
        if event_type == "step_start":
            step_id = obj.get("id")
            if not isinstance(step_id, str):
                part = obj.get("part")
                step_id = part.get("id") if isinstance(part, dict) else None
            if isinstance(step_id, str) and step_id:
                self._current_part_id = step_id
        elif event_type in {"step_finish", "done"}:
            return self._flush_lifecycle(event_type, obj)
        return iter(())

    def _flush_lifecycle(
        self, event_type: str, obj: dict[str, object]
    ) -> Iterator[AgentOutputLine]:
        if event_type == "step_finish":
            current = self._current_part_id
            if current and current in self._accumulators:
                yield from self._dispatcher._flush_accumulator(current)
            self._current_part_id = None
            cut_off = cut_off_in_step(obj)
            if cut_off is not None:
                yield AgentOutputLine(type="error", content=cut_off.text, metadata=obj)
            return
        yield from self.flush_accumulators()
        self._current_part_id = None
        yield AgentOutputLine(type="stop", raw=event_type, metadata={"type": event_type})

    def _dispatch_json_object(
        self,
        obj: dict[str, object],
        raw: str,
        source_timestamp: str | None = None,
    ) -> Iterator[AgentOutputLine]:
        del source_timestamp
        yield from self._dispatcher.dispatch(obj, raw)

    @staticmethod
    def _tool_call_id(part: dict[str, object]) -> str | None:
        for key in ("callID", "callId"):
            value = part.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    def _record_tool_dispatch(self, part: dict[str, object]) -> None:
        call_id = self._tool_call_id(part)
        if call_id is not None and call_id not in self._dispatched_tool_call_ids:
            self._dispatched_tool_call_ids.append(call_id)

    def _tool_call_was_dispatched(self, part: dict[str, object]) -> bool:
        call_id = self._tool_call_id(part)
        return call_id is not None and call_id in self._dispatched_tool_call_ids

    def _finish_tool_call(self, part: dict[str, object]) -> None:
        call_id = self._tool_call_id(part)
        if call_id is not None:
            with contextlib.suppress(ValueError):
                self._dispatched_tool_call_ids.remove(call_id)

    def flush_accumulators(self) -> Iterator[AgentOutputLine]:
        for key in list(self._accumulators.keys()):
            if key not in self._accumulators:
                continue
            acc = self._accumulators.pop(key)
            yield from acc.flush(kind="text")
