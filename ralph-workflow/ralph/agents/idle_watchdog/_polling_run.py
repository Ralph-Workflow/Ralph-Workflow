from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

SLOW_CALL_SECONDS: Final[float] = 3.0
_POLLING_LIMIT_SECONDS: Final[float] = 3600.0
MAX_CYCLE_FINGERPRINTS: Final[int] = 4
_MIN_CALLS: Final[int] = 5


@dataclass
class PollingRun:
    first_at: float = 0.0
    last_at: float = 0.0
    calls: int = 0
    distinct_calls: set[str] = field(default_factory=set)

    def note(self, now: float, call: str) -> None:
        is_new = call not in self.distinct_calls
        if not self.calls or (is_new and len(self.distinct_calls) >= MAX_CYCLE_FINGERPRINTS):
            self.first_at = now
            self.calls = 0
            self.distinct_calls = set()
        self.distinct_calls.add(call)
        self.last_at = now
        self.calls += 1

    def outlasted_its_limit(self) -> bool:
        return self.calls >= _MIN_CALLS and self.last_at - self.first_at >= _POLLING_LIMIT_SECONDS


__all__ = ["MAX_CYCLE_FINGERPRINTS", "SLOW_CALL_SECONDS", "PollingRun"]
