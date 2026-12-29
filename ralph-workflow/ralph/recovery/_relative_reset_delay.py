from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RelativeResetDelay:
    duration_ms: int


__all__ = ["RelativeResetDelay"]
