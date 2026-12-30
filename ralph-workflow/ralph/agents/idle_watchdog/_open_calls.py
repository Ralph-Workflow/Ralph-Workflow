from __future__ import annotations

from collections import deque


class OpenCalls:
    def __init__(self) -> None:
        self._open: deque[tuple[str | None, str, float]] = deque(maxlen=64)

    def start(self, call_id: str | None, call: str, now: float) -> None:
        self._open.append((call_id, call, now))

    def finish(self, call_id: str | None, now: float) -> tuple[str, float] | None:
        for started in reversed(self._open):
            started_id, call, started_at = started
            if call_id is None or started_id == call_id:
                self._open.remove(started)
                return call, now - started_at
        return None


__all__ = ["OpenCalls"]
