from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from typing import TYPE_CHECKING, Final, NamedTuple, cast

from ralph.agents.invoke._quota_detection import provider_quota_stderr_line_matches
from ralph.agents.parsers.content_channel import ProviderText
from ralph.timeout_defaults import PROVIDER_THROTTLE_GRACE_SECONDS

if TYPE_CHECKING:
    from ralph.agents.clock import Clock

_ERROR_LOG_LINE: Final = re.compile(r"^timestamp=(?P<at>\S+) level=ERROR run=\S+ message=")
_LEAD_STREAM_ERROR: Final = re.compile(
    r'message="stream error" providerID=.*? small=false .*?\bmode=primary '
    r'.*?\berror\.error(?:\.message)?=(?P<detail>"(?:[^"\\]|\\.)*")'
)


class _LimitError(NamedTuple):
    logged_at_ms: float
    seen_at: float


def _lead_limit_detail(log_line: str) -> str | None:
    match = _LEAD_STREAM_ERROR.search(log_line)
    if match is None:
        return None
    try:
        detail = cast("object", json.loads(match["detail"], strict=False))
    except ValueError:
        return None
    if not isinstance(detail, str) or not provider_quota_stderr_line_matches(ProviderText(detail)):
        return None
    return detail


def _output_time_ms(stdout_line: str) -> float | None:
    try:
        event = cast("object", json.loads(stdout_line))
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    fields = cast("dict[str, object]", event)
    at_ms = fields.get("timestamp")
    if fields.get("type") == "error" or not isinstance(at_ms, int | float):
        return None
    return float(at_ms)


class OpenCodeThrottle:
    __slots__ = ("__weakref__", "_clock", "_detail", "_first", "_latest", "_lock", "_waiting_since")

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._detail: str | None = None
        self._first: _LimitError | None = None
        self._latest: _LimitError | None = None
        self._waiting_since = 0.0

    def consume_log_line(self, stderr_line: str) -> bool:
        logged = _ERROR_LOG_LINE.match(stderr_line)
        if logged is None:
            return False
        detail = _lead_limit_detail(stderr_line)
        if detail is None:
            return True
        try:
            logged_at_ms = datetime.fromisoformat(logged["at"]).timestamp() * 1000
        except ValueError:
            return True
        error = _LimitError(logged_at_ms, self._clock.monotonic())
        with self._lock:
            self._detail = detail
            self._latest = error
            if self._first is None:
                self._first = error
                self._waiting_since = error.seen_at
        return True

    def observe_output(self, stdout_line: str) -> None:
        with self._lock:
            if self._first is None or self._latest is None:
                return
            output_ms = _output_time_ms(stdout_line)
            if output_ms is None or output_ms <= self._first.logged_at_ms:
                return
            if output_ms > self._latest.logged_at_ms:
                self._first = self._latest = self._detail = None
                return
            self._first = self._latest
            self._waiting_since = self._latest.seen_at

    def observe_child_progress(self) -> None:
        with self._lock:
            self._waiting_since = self._clock.monotonic()

    def unrelieved_limit(self) -> str | None:
        with self._lock:
            waited = self._clock.monotonic() - self._waiting_since
            return self._detail if waited >= PROVIDER_THROTTLE_GRACE_SECONDS else None


__all__ = ["OpenCodeThrottle"]
