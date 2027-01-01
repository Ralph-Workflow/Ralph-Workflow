from __future__ import annotations

import json
import time
from collections import deque
from typing import TYPE_CHECKING, Final, cast

from .working_children import WorkingChildren

if TYPE_CHECKING:
    from collections.abc import Callable

_CHILD_LIMIT_SECONDS: Final[float] = 1800.0
_RESUMED_CHILD: Final[str] = "resumed"
_ENDED_STATUSES: Final[frozenset[object]] = frozenset(
    {"completed", "errored", "shutdown", "interrupted", "not_found"}
)


def _completed_item(line: str) -> dict[str, object]:
    if '"collab_tool_call"' not in line and '"sub_agent_activity"' not in line:
        return {}
    try:
        parsed = cast("object", json.loads(line, strict=False))
    except ValueError:
        return {}
    event = cast("dict[str, object]", parsed) if isinstance(parsed, dict) else {}
    item = event.get("item")
    if event.get("type") != "item.completed" or not isinstance(item, dict):
        return {}
    return cast("dict[str, object]", item)


def _reported_statuses(item: dict[str, object]) -> dict[str, object]:
    states = item.get("agents_states")
    if not isinstance(states, dict):
        return {}
    return {
        thread_id: cast("dict[str, object]", state).get("status")
        for thread_id, state in cast("dict[str, object]", states).items()
        if isinstance(state, dict)
    }


class CodexChildren:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._children = WorkingChildren(clock=clock, silence_limit_seconds=_CHILD_LIMIT_SECONDS)
        self._thread_ids: deque[str] = deque(maxlen=64)

    def observe_line(self, line: str) -> None:
        item = _completed_item(line)
        if item.get("type") == "sub_agent_activity":
            self._note_activity_kind(item.get("kind"))
        elif item.get("type") == "collab_tool_call":
            self._note_collaboration(item)

    def any_working(self) -> bool:
        return self._children.any_working()

    def thread_ids(self) -> tuple[str, ...]:
        return tuple(self._thread_ids)

    def _note_thread(self, thread_id: str) -> None:
        if thread_id not in self._thread_ids:
            self._thread_ids.append(thread_id)
        self._children.note_activity(thread_id)

    def _note_thread_end(self, thread_id: str) -> None:
        if thread_id in self._thread_ids:
            self._thread_ids.remove(thread_id)
        self._children.note_end(thread_id)

    def _note_activity_kind(self, kind: object) -> None:
        if kind == "interacted":
            if not self._children.any_working():
                self._children.note_activity(_RESUMED_CHILD)
        elif kind != "started":
            self._children.note_end_of_oldest()

    def _note_collaboration(self, item: dict[str, object]) -> None:
        receivers = item.get("receiver_thread_ids")
        if item.get("tool") == "spawn_agent" and isinstance(receivers, list):
            for receiver in cast("list[object]", receivers):
                if isinstance(receiver, str):
                    self._note_thread(receiver)
        for thread_id, status in _reported_statuses(item).items():
            if item.get("tool") == "close_agent" or status in _ENDED_STATUSES:
                self._note_thread_end(thread_id)
            else:
                self._note_thread(thread_id)


__all__ = ["CodexChildren"]
