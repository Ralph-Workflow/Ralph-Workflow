from __future__ import annotations

import json
import re
from collections import Counter, deque
from typing import TYPE_CHECKING, Final, cast

from ralph.agents.idle_watchdog._error_run import ErrorRun
from ralph.agents.idle_watchdog._open_calls import OpenCalls
from ralph.agents.idle_watchdog._polling_run import (
    MAX_CYCLE_FINGERPRINTS,
    SLOW_CALL_SECONDS,
    PollingRun,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ralph.agents.clock import Clock

__all__ = ["RepetitionTracker"]


_MIN_EVENT_DEQUE_CAP = 256


def _derive_event_maxlen(window_count: int | None) -> int:
    return max((window_count or 0) * 8, _MIN_EVENT_DEQUE_CAP)


_ISO_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:?\d{2}|z)?"
)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_LONG_HEX = re.compile(r"\b[0-9a-f]{8,}\b")
_LONG_INT = re.compile(r"\d{7,}")
_WHITESPACE = re.compile(r"\s+")
_DIAGNOSTIC_PREVIEW_CHARS = 512


_WAIT_TOOLS: Final[frozenset[str]] = frozenset({"bg_wait", "exec_wait", "subagent_wait"})


def _base_tool_name(name: str) -> str:
    for separator in ("__", ".", "/"):
        name = name.rsplit(separator, 1)[-1]
    return name


def _names_wait_tool(name: str) -> bool:
    base = _base_tool_name(name)
    return base in _WAIT_TOOLS or any(base.endswith(f"_{tool}") for tool in _WAIT_TOOLS)


def _is_wait_tool(name: str, tool_args: object) -> bool:
    if _names_wait_tool(name):
        return True
    if _base_tool_name(name) == "call_mcp_tool" and isinstance(tool_args, dict):
        inner = cast("dict[str, object]", tool_args).get("ToolName")
        return isinstance(inner, str) and _names_wait_tool(inner)
    return False


def _tool_call_fingerprint(tool_name: str, tool_args: object) -> str:
    try:
        args_blob = json.dumps(tool_args, sort_keys=True, default=str)
    except TypeError:
        args_blob = repr(tool_args)
    return f"{tool_name}|{args_blob}"


def _tool_args_preview(tool_args: object) -> str:
    try:
        preview = json.dumps(tool_args, sort_keys=True, default=str)
    except TypeError:
        preview = repr(tool_args)
    if len(preview) > _DIAGNOSTIC_PREVIEW_CHARS:
        return preview[: _DIAGNOSTIC_PREVIEW_CHARS - 3] + "..."
    return preview


class RepetitionTracker:
    def __init__(
        self,
        clock: Clock,
        *,
        consecutive_threshold: int | None,
        window_count: int | None,
        window_seconds: float | None,
    ) -> None:
        self._clock = clock
        self._consecutive_threshold = consecutive_threshold
        self._window_count = window_count
        self._window_seconds = window_seconds
        self._event_maxlen: int = _derive_event_maxlen(window_count)
        self._events: deque[tuple[str, float]] = deque(maxlen=self._event_maxlen)
        self._last_fingerprint: str | None = None
        self._consecutive = 0
        self._tool_events: deque[tuple[str, float]] = deque(maxlen=self._event_maxlen)
        self._inflight_tool_call_ids: set[str] = set()
        self._inflight_tool_call_id_order: deque[str] = deque()
        self._last_tool_fingerprint: str | None = None
        self._last_tool_name: str | None = None
        self._last_tool_args_preview: str | None = None
        self._tool_consecutive = 0
        self._calls_since_error: set[str] = set()
        self._error_runs: dict[str, ErrorRun] = {}
        self._last_call: str | None = None
        self._unknown_calls = 0
        self._last_call_was_slow = False
        self._open_calls = OpenCalls()
        self._polling_run = PollingRun()

    @property
    def event_buffer_maxlen(self) -> int:
        return self._event_maxlen

    @staticmethod
    def fingerprint(message: str) -> str:
        text = message.lower()
        text = _ISO_TIMESTAMP.sub("<ts>", text)
        text = _UUID.sub("<uuid>", text)
        text = _LONG_HEX.sub("<hex>", text)
        text = _LONG_INT.sub("<n>", text)
        return _WHITESPACE.sub(" ", text).strip()

    def note_error(self, message: str) -> None:
        fingerprint = self.fingerprint(message)
        now = self._clock.monotonic()
        self._prune(now)
        run = self._error_runs.get(fingerprint)
        if run is None:
            run = self._error_runs[fingerprint] = ErrorRun(first_at=now, last_at=now)
            self._consecutive = 0
        run.note(now, self._last_call, was_slow=self._last_call_was_slow)
        self._consecutive = self._consecutive + 1 if fingerprint == self._last_fingerprint else 1
        self._last_fingerprint = fingerprint
        self._events.append((fingerprint, now))
        self._calls_since_error.clear()

    def mark_tool_call(
        self,
        tool_name: str,
        tool_args: object,
        *,
        call_id: str | None = None,
    ) -> None:
        if call_id is not None:
            normalized_id = call_id.strip()
            if normalized_id:
                if normalized_id in self._inflight_tool_call_ids:
                    return
                self._remember_inflight_tool_call_id(normalized_id)
        now = self._clock.monotonic()
        name = tool_name or "unknown"
        call = self._identify_call(name, tool_args)
        self._last_call = call
        self._last_call_was_slow = False
        if _is_wait_tool(name, tool_args):
            self.note_progress()
        elif tool_args is not None:
            self._note_known_call(call, now)
            self._last_tool_name = name
            self._last_tool_args_preview = _tool_args_preview(tool_args)
        self._open_calls.start(call_id, call, now)

    def _identify_call(self, name: str, tool_args: object) -> str:
        if tool_args is not None:
            return _tool_call_fingerprint(name, tool_args)
        self._unknown_calls += 1
        return f"{name}#{self._unknown_calls}"

    def _note_known_call(self, call: str, now: float) -> None:
        self._note_call_after_error(call)
        self._polling_run.note(now, call)
        if call == self._last_tool_fingerprint:
            self._tool_consecutive += 1
        else:
            self._last_tool_fingerprint = call
            self._tool_consecutive = 1
        self._tool_events.append((call, now))
        self._prune_tool(now)

    def note_tool_result(self, *, call_id: str | None = None) -> None:
        self.note_tool_boundary()
        finished = self._open_calls.finish(call_id, self._clock.monotonic())
        if finished is not None:
            self._note_finished_call(*finished)

    def note_reported_duration(self, took_seconds: float) -> None:
        finished = self._open_calls.finish(None, self._clock.monotonic())
        if finished is not None:
            self._note_finished_call(finished[0], took_seconds)

    def _note_finished_call(self, call: str, took_seconds: float) -> None:
        self._last_call = call
        self._last_call_was_slow = took_seconds >= SLOW_CALL_SECONDS
        if self._last_call_was_slow:
            self._tool_events.clear()
            self._tool_consecutive = 0

    def _note_call_after_error(self, fingerprint: str) -> None:
        if not self._events:
            return
        for run in self._error_runs.values():
            run.note_call(fingerprint)
        self._calls_since_error.add(fingerprint)
        if len(self._calls_since_error) > MAX_CYCLE_FINGERPRINTS:
            self._events.clear()
            self._error_runs.clear()
            self._calls_since_error.clear()
            self._consecutive = 0
            self._last_fingerprint = None

    def note_tool_boundary(self) -> None:
        self._inflight_tool_call_ids.clear()
        self._inflight_tool_call_id_order.clear()

    def _remember_inflight_tool_call_id(self, call_id: str) -> None:
        if len(self._inflight_tool_call_id_order) >= self._event_maxlen:
            evicted = self._inflight_tool_call_id_order.popleft()
            self._inflight_tool_call_ids.discard(evicted)
        self._inflight_tool_call_id_order.append(call_id)
        self._inflight_tool_call_ids.add(call_id)

    def note_progress(self) -> None:
        self._consecutive = 0
        self._last_fingerprint = None
        self._tool_consecutive = 0
        self._last_tool_fingerprint = None
        self._last_tool_name = None
        self._last_tool_args_preview = None
        self._polling_run = PollingRun()

    def diagnostic(self) -> dict[str, str | int]:
        diagnostic: dict[str, str | int] = {}
        if self._last_fingerprint is not None:
            diagnostic["error_fingerprint"] = self._last_fingerprint
            diagnostic["error_consecutive"] = self._consecutive
        if self._last_tool_name is not None:
            diagnostic["tool_name"] = self._last_tool_name
            diagnostic["tool_args_preview"] = self._last_tool_args_preview or "{}"
            diagnostic["tool_consecutive"] = self._tool_consecutive
        return diagnostic

    def tripped(self) -> bool:
        if self._error_dimension_tripped():
            return True
        return self._tool_dimension_tripped()

    def tripped_tool_dimension(self) -> bool:
        return self._tool_dimension_tripped() and not self._error_dimension_tripped()

    def error_loop_may_still_end(self) -> bool:
        if self._tool_dimension_tripped():
            return False
        fingerprint = _most_frequent_fingerprint(self._events)
        run = self._error_runs.get(fingerprint) if fingerprint is not None else None
        return run is not None and not run.outlasted_its_limit()

    def _error_dimension_tripped(self) -> bool:
        if (
            self._consecutive_threshold is not None
            and self._consecutive >= self._consecutive_threshold
        ):
            return True
        if self._window_count is not None and self._window_seconds is not None:
            now = self._clock.monotonic()
            self._prune(now)
            if _max_fingerprint_count(self._events) >= self._window_count:
                return True
        return False

    def _tool_dimension_tripped(self) -> bool:
        if self._polling_run.outlasted_its_limit():
            return True
        if (
            self._consecutive_threshold is not None
            and self._tool_consecutive >= self._consecutive_threshold
        ):
            return True
        if self._window_count is not None and self._window_seconds is not None:
            now = self._clock.monotonic()
            self._prune_tool(now)
            repeats = _max_fingerprint_count(self._tool_events)
            if repeats >= self._window_count and _window_is_cycling(self._tool_events):
                return True
        return False

    def _prune(self, now: float) -> None:
        if self._window_seconds is None:
            return
        cutoff = now - self._window_seconds
        while self._events and self._events[0][1] < cutoff:
            self._events.popleft()
        live = {fingerprint for fingerprint, _ in self._events}
        for fingerprint in tuple(self._error_runs):
            if fingerprint not in live:
                del self._error_runs[fingerprint]

    def _prune_tool(self, now: float) -> None:
        if self._window_seconds is None:
            return
        cutoff = now - self._window_seconds
        while self._tool_events and self._tool_events[0][1] < cutoff:
            self._tool_events.popleft()


def _window_is_cycling(events: Iterable[tuple[str, float]]) -> bool:
    distinct: set[str] = set()
    for fingerprint, _ in events:
        distinct.add(fingerprint)
        if len(distinct) > MAX_CYCLE_FINGERPRINTS:
            return False
    return True


def _most_frequent_fingerprint(events: Iterable[tuple[str, float]]) -> str | None:
    counts = Counter(fingerprint for fingerprint, _ in events)
    return counts.most_common(1)[0][0] if counts else None


def _max_fingerprint_count(events: Iterable[tuple[str, float]]) -> int:
    counts: dict[str, int] = {}
    top = 0
    for fingerprint, _ in events:
        running = counts.get(fingerprint, 0) + 1
        counts[fingerprint] = running
        top = max(top, running)
    return top
