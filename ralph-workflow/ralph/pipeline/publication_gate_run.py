from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ralph.pipeline.memory_stall import MemoryStall


@dataclass(frozen=True)
class PublicationGateRun:
    exit_code: int
    output: str
    timed_out: bool = False
    elapsed_seconds: float = 0.0
    cpu_pressure_percent: float | None = None
    memory_stall: MemoryStall | None = None


__all__ = ["PublicationGateRun"]
