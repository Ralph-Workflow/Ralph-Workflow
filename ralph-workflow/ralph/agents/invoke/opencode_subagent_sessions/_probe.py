from __future__ import annotations

import time
from collections import OrderedDict
from typing import TYPE_CHECKING

from loguru import logger

from ._child_part import (
    TURN_END_KIND,
    TURN_START_KIND,
    OpenCodeChildPart,
    summarize_child_part,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from ._part_source import OpenCodeChildPartSource

_MAX_SEEN_PARTS: int = 512
_MAX_KNOWN_CHILDREN: int = 64


class OpenCodeSubagentSessionProbe:
    __slots__ = (
        "__weakref__",
        "_child_end_sink",
        "_child_last_update",
        "_child_progress_sink",
        "_closed",
        "_ended_children",
        "_known_children",
        "_last_poll_at",
        "_last_status_at",
        "_latest_summary",
        "_monotonic",
        "_parent_session_id",
        "_poll_interval",
        "_seen",
        "_since_ms",
        "_source",
        "_status_interval",
        "_subagent_sink",
        "_updates_since_status",
    )

    def __init__(
        self,
        *,
        source: OpenCodeChildPartSource,
        parent_session_id: Callable[[], str | None],
        subagent_sink: Callable[[str], None],
        child_progress_sink: Callable[[str], None],
        child_end_sink: Callable[[str], None] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock_ms: Callable[[], int] | None = None,
        poll_interval_seconds: float = 2.0,
        status_interval_seconds: float = 30.0,
    ) -> None:
        self._source = source
        self._parent_session_id = parent_session_id
        self._subagent_sink = subagent_sink
        self._child_progress_sink = child_progress_sink
        self._child_end_sink = child_end_sink
        self._monotonic = monotonic
        wall = wall_clock_ms or _default_wall_clock_ms
        self._since_ms: int = wall()
        self._poll_interval = poll_interval_seconds
        self._status_interval = status_interval_seconds
        self._last_poll_at: float | None = None
        self._last_status_at: float | None = None
        self._updates_since_status = 0
        self._latest_summary: str | None = None
        self._seen: OrderedDict[tuple[str, int], None] = OrderedDict()
        self._known_children: OrderedDict[str, None] = OrderedDict()
        self._ended_children: OrderedDict[str, None] = OrderedDict()
        self._child_last_update: OrderedDict[str, float] = OrderedDict()
        self._closed = False

    def poll(self) -> int:
        if self._closed:
            return 0
        now = self._monotonic()
        if self._last_poll_at is not None and now - self._last_poll_at < self._poll_interval:
            return 0
        self._last_poll_at = now
        parent_id = self._parent_session_id()
        if not parent_id:
            return 0
        try:
            parts = self._source.fetch(parent_id, self._since_ms)
        except (OSError, RuntimeError, ValueError, KeyError, AttributeError):
            logger.debug("opencode subagent probe: store read failed (suppressed)")
            return 0
        forwarded = 0
        for part in parts:
            key = (part.part_id, part.time_updated_ms)
            if key in self._seen:
                continue
            self._remember_seen(key)
            self._since_ms = max(self._since_ms, part.time_updated_ms)
            self._announce_child(part)
            self._child_last_update[part.child_session_id] = now
            self._child_last_update.move_to_end(part.child_session_id)
            while len(self._child_last_update) > _MAX_KNOWN_CHILDREN:
                self._child_last_update.popitem(last=False)
            summary = summarize_child_part(part)
            self._latest_summary = summary
            self._forward(part, summary)
            forwarded += 1
        self._updates_since_status += forwarded
        self._maybe_log_status(now)
        return forwarded

    def recently_active_children(self, *, within_seconds: float) -> tuple[str, ...]:
        now = self._monotonic()
        return tuple(
            child
            for child, updated_at in self._child_last_update.items()
            if now - updated_at <= within_seconds
        )

    def unfinished_children(self, *, within_seconds: float) -> tuple[str, ...]:
        active = self.recently_active_children(within_seconds=within_seconds)
        return tuple(child for child in active if child not in self._ended_children)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._source.close()
        except (OSError, RuntimeError, ValueError, AttributeError):
            logger.debug("opencode subagent probe: source close failed (suppressed)")

    def _remember_seen(self, key: tuple[str, int]) -> None:
        self._seen[key] = None
        while len(self._seen) > _MAX_SEEN_PARTS:
            self._seen.popitem(last=False)

    def _announce_child(self, part: OpenCodeChildPart) -> None:
        if part.child_session_id in self._known_children:
            return
        self._known_children[part.child_session_id] = None
        while len(self._known_children) > _MAX_KNOWN_CHILDREN:
            self._known_children.popitem(last=False)
        logger.info(
            "opencode subagent started: agent={} title={!r} session={}",
            part.agent or "?",
            part.title,
            part.child_session_id,
        )

    def _forward(self, part: OpenCodeChildPart, summary: str) -> None:
        child_session_id = part.child_session_id
        self._note_turn(part)
        try:
            self._child_progress_sink(child_session_id)
            if child_session_id in self._ended_children and self._child_end_sink is not None:
                self._child_end_sink(child_session_id)
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
            logger.debug("opencode subagent probe: child progress sink raised (suppressed)")
        try:
            self._subagent_sink(summary)
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
            logger.debug("opencode subagent probe: subagent sink raised (suppressed)")

    def _note_turn(self, part: OpenCodeChildPart) -> None:
        if part.kind == TURN_START_KIND:
            self._ended_children.pop(part.child_session_id, None)
        elif part.kind == TURN_END_KIND:
            self._ended_children[part.child_session_id] = None
            while len(self._ended_children) > _MAX_KNOWN_CHILDREN:
                self._ended_children.popitem(last=False)

    def _maybe_log_status(self, now: float) -> None:
        if self._updates_since_status == 0:
            return
        if self._last_status_at is not None and now - self._last_status_at < self._status_interval:
            return
        self._last_status_at = now
        logger.debug(
            "opencode subagents: {} store update(s); {} child session(s) seen, {} of them ended;"
            " latest={}",
            self._updates_since_status,
            len(self._known_children),
            len(self._ended_children),
            self._latest_summary,
        )
        self._updates_since_status = 0


def _default_wall_clock_ms() -> int:
    return int(time.time() * 1000)


__all__ = ["OpenCodeSubagentSessionProbe"]
