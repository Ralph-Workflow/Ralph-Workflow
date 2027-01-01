from __future__ import annotations

import time
from collections import deque
from typing import TYPE_CHECKING

from ralph.timeout_defaults import IDLE_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable


class WorkingChildren:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        silence_limit_seconds: float = IDLE_TIMEOUT_SECONDS,
    ) -> None:
        self._clock = clock
        self._silence_limit_seconds = silence_limit_seconds
        self._last_active_at: deque[tuple[str, float]] = deque(maxlen=64)

    def note_activity(self, child_id: str) -> None:
        self.note_end(child_id)
        self._last_active_at.append((child_id, self._clock()))

    def note_end(self, child_id: str) -> None:
        for child in tuple(self._last_active_at):
            if child[0] == child_id:
                self._last_active_at.remove(child)

    def note_end_of_oldest(self) -> None:
        if self._last_active_at:
            self._last_active_at.popleft()

    def seconds_since_activity(self) -> float | None:
        active_at = [at for _, at in tuple(self._last_active_at)]
        return max(0.0, self._clock() - max(active_at)) if active_at else None

    def any_working(self) -> bool:
        return self.working_count() > 0

    def working_count(self) -> int:
        oldest_allowed = self._clock() - self._silence_limit_seconds
        return sum(active_at > oldest_allowed for _, active_at in tuple(self._last_active_at))


__all__ = ["WorkingChildren"]
