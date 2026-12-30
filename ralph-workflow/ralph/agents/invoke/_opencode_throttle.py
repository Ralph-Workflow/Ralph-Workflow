from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from typing import TYPE_CHECKING, Final, NamedTuple, cast

from ralph.agents.invoke._provider_overloaded_error import ProviderOverloadedError
from ralph.agents.invoke._quota_detection import provider_quota_stderr_line_matches
from ralph.agents.invoke._quota_exhausted_error import QuotaExhaustedError
from ralph.agents.parsers.content_channel import ProviderText
from ralph.checked_accessors import as_str_list
from ralph.recovery._provider_stated_reset import provider_stated_reset_ms
from ralph.recovery.failure_classifier import is_provider_overload_message
from ralph.timeout_defaults import PROVIDER_THROTTLE_GRACE_SECONDS

if TYPE_CHECKING:
    from ralph.agents.clock import Clock

_LOG_LINE: Final = re.compile(r"^timestamp=\S+ level=[A-Z]+ run=\S+ ")
_MODEL_REQUEST: Final = re.compile(
    r"^timestamp=(\S+) level=[A-Z]+ run=\S+ "
    r'message=(stream|"stream error") providerID=\S+ modelID=\S+ '
    r"session\.id=(\S+) small=false "
)
_ERROR_TEXT: Final = re.compile(r'\berror\.error(?:\.message)?=(?P<detail>"(?:[^"\\]|\\.)*")')

_USED_UP_MARKERS: Final = (
    "token plan usage limit has been reached",
    "weekly/monthly limit exhausted",
    "insufficient_quota",
    "insufficient quota",
    "insufficient credits",
    "insufficient balance",
    "credit balance is too low",
    "credits exhausted",
    "out of credits",
    "no credits remaining",
    "billing hard limit reached",
    "spend limit reached",
)


class _Refusal(NamedTuple):
    detail: str
    error_type: type[QuotaExhaustedError]


class _LoggedAt(NamedTuple):
    epoch_ms: float
    seen_at: float


def _refusal_in(log_line: str) -> _Refusal | None:
    match = _ERROR_TEXT.search(log_line)
    if match is None:
        return None
    try:
        detail = cast("object", json.loads(match["detail"], strict=False))
    except ValueError:
        return None
    if not isinstance(detail, str):
        return None
    if provider_quota_stderr_line_matches(ProviderText(detail)):
        return _Refusal(detail, QuotaExhaustedError)
    if is_provider_overload_message(detail):
        return _Refusal(detail, ProviderOverloadedError)
    return None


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
    __slots__ = (
        "__weakref__",
        "_child_progress_at",
        "_clock",
        "_first",
        "_latest",
        "_lead_session_id",
        "_lock",
        "_refusal",
        "_request_pending",
        "_waiting_since",
    )

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._lead_session_id: str | None = None
        self._refusal: _Refusal | None = None
        self._request_pending = False
        self._first: _LoggedAt | None = None
        self._latest: _LoggedAt | None = None
        self._waiting_since = 0.0
        self._child_progress_at: float | None = None

    def consume_log_line(self, stderr_line: str) -> bool:
        if _LOG_LINE.match(stderr_line) is None:
            return False
        request = _MODEL_REQUEST.match(stderr_line)
        if request is None:
            return True
        logged_at, kind, session_id = as_str_list(list(request.groups()))
        with self._lock:
            if self._lead_session_id is None:
                self._lead_session_id = session_id
            if session_id != self._lead_session_id:
                return True
            self._request_pending = kind == "stream"
            if not self._request_pending:
                self._note_error(stderr_line, logged_at)
        return True

    def confirm_lead(self, session_id: str) -> None:
        with self._lock:
            if session_id == self._lead_session_id:
                return
            self._lead_session_id = session_id
            self._request_pending = False
            self._first = self._latest = self._refusal = None

    def _note_error(self, log_line: str, logged_at: str) -> None:
        refusal = _refusal_in(log_line)
        if refusal is None:
            return
        try:
            epoch_ms = datetime.fromisoformat(logged_at).timestamp() * 1000
        except ValueError:
            return
        self._refusal = refusal
        self._latest = _LoggedAt(epoch_ms, self._clock.monotonic())
        if self._first is None:
            self._first = self._latest
            self._waiting_since = self._latest.seen_at

    def observe_output(self, stdout_line: str) -> None:
        with self._lock:
            if self._first is None or self._latest is None:
                return
            output_ms = _output_time_ms(stdout_line)
            if output_ms is None or output_ms <= self._first.epoch_ms:
                return
            if output_ms > self._latest.epoch_ms:
                self._first = self._latest = self._refusal = None
                return
            self._first = self._latest
            self._waiting_since = self._latest.seen_at

    def observe_child_progress(self) -> None:
        with self._lock:
            self._waiting_since = self._child_progress_at = self._clock.monotonic()

    def used_up_refusal(self) -> _Refusal | None:
        with self._lock:
            refusal = self._refusal
            if self._request_pending or refusal is None or not self._names_a_used_up_plan(refusal):
                return None
            if self._child_progress_at is None:
                return refusal
            silent_for = self._clock.monotonic() - self._child_progress_at
            return refusal if silent_for >= PROVIDER_THROTTLE_GRACE_SECONDS else None

    def _names_a_used_up_plan(self, refusal: _Refusal) -> bool:
        if refusal.error_type is not QuotaExhaustedError:
            return False
        reset_ms = provider_stated_reset_ms(refusal.detail, now_utc=self._clock.now_utc())
        if reset_ms is not None:
            return reset_ms > PROVIDER_THROTTLE_GRACE_SECONDS * 1000
        detail = refusal.detail.casefold()
        return any(marker in detail for marker in _USED_UP_MARKERS)

    def unrelieved_refusal(self) -> _Refusal | None:
        with self._lock:
            if self._request_pending:
                return None
            waited = self._clock.monotonic() - self._waiting_since
            return self._refusal if waited >= PROVIDER_THROTTLE_GRACE_SECONDS else None


__all__ = ["OpenCodeThrottle"]
