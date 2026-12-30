from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

_REPEATED_FAILURES: Final[int] = 5
_SAME_CALLS_LIMIT_SECONDS: Final[float] = 300.0
_OTHER_FAILURES_LIMIT_SECONDS: Final[float] = 900.0


@dataclass
class ErrorRun:
    first_at: float
    last_at: float
    failed_calls: set[str] = field(default_factory=set)
    repeated_failures: int = 0
    failures: int = 0
    tried_calls: set[int] = field(default_factory=set)

    def note(self, now: float, call: str | None, *, was_slow: bool) -> None:
        self.last_at = now
        self.failures += 1
        if call is not None and call not in self.failed_calls:
            self.failed_calls.add(call)
        elif not was_slow:
            self.repeated_failures += 1

    def note_call(self, call: str) -> None:
        self.tried_calls.add(hash(call))

    def outlasted_its_limit(self) -> bool:
        if not self.failed_calls:
            return True
        lasted = self.last_at - self.first_at
        if self.repeated_failures >= _REPEATED_FAILURES:
            return lasted >= _SAME_CALLS_LIMIT_SECONDS
        return lasted >= _OTHER_FAILURES_LIMIT_SECONDS and not self._is_mostly_new_work()

    def _is_mostly_new_work(self) -> bool:
        return len(self.tried_calls) > 2 * self.failures


__all__ = ["ErrorRun"]
