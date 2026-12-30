from __future__ import annotations

import json
import threading
from typing import TYPE_CHECKING, cast

from ralph.agents.invoke._pi_exit_signals import _is_pi_agent, _turn_completed
from ralph.timeout_defaults import PROVIDER_THROTTLE_GRACE_SECONDS

if TYPE_CHECKING:
    from ralph.agents.clock import Clock


def _event_of(line: str) -> dict[str, object]:
    try:
        event = cast("object", json.loads(line))
    except ValueError:
        return {}
    return cast("dict[str, object]", event) if isinstance(event, dict) else {}


def _recovered(event: dict[str, object]) -> bool:
    if event.get("type") == "auto_retry_end":
        return event.get("success") is True
    return event.get("type") == "message_end" and _turn_completed(event.get("message"))


def _gave_up(event: dict[str, object]) -> bool:
    return event.get("type") == "agent_settled" or (
        event.get("type") == "auto_retry_end" and event.get("success") is False
    )


class PiRetryLadder:
    __slots__ = ("_clock", "_last_seen_at", "_lock", "_refusal")

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._refusal: str | None = None
        self._last_seen_at = 0.0

    def hold(self, refusal: str) -> None:
        with self._lock:
            self._refusal = refusal
            self._last_seen_at = self._clock.monotonic()

    def final_refusal(self, stdout_line: str) -> str | None:
        with self._lock:
            if self._refusal is None:
                return None
            self._last_seen_at = self._clock.monotonic()
            event = _event_of(stdout_line)
            if _recovered(event):
                self._refusal = None
            return self._refusal if _gave_up(event) else None

    def observe_child_progress(self) -> None:
        with self._lock:
            self._last_seen_at = self._clock.monotonic()

    def refusal_at_end_of_output(self) -> str | None:
        with self._lock:
            return self._refusal

    def silent_refusal(self) -> str | None:
        with self._lock:
            silent_for = self._clock.monotonic() - self._last_seen_at
            return self._refusal if silent_for >= PROVIDER_THROTTLE_GRACE_SECONDS else None


def without_recovered_refusals(agent_name: str, output: list[str]) -> list[str]:
    if not _is_pi_agent(agent_name):
        return output
    for index in range(len(output) - 1, -1, -1):
        if _recovered(_event_of(output[index])):
            return output[index + 1 :]
    return output


__all__ = ["PiRetryLadder", "without_recovered_refusals"]
