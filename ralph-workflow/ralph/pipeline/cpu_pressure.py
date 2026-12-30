from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable

_CPU_PRESSURE_FILE: Final[Path] = Path("/proc/pressure/cpu")
_MICROSECONDS: Final[float] = 1_000_000.0


class CpuPressure:
    def __init__(
        self,
        pressure_file: Path = _CPU_PRESSURE_FILE,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._file = pressure_file
        self._monotonic = monotonic
        self._started = monotonic()
        self._waited_before = self._waited_seconds()

    def percent(self) -> float | None:
        waited, elapsed = self._waited_seconds(), self._monotonic() - self._started
        if waited is None or self._waited_before is None or elapsed <= 0:
            return None
        return min(100.0, max(0.0, 100.0 * (waited - self._waited_before) / elapsed))

    def _waited_seconds(self) -> float | None:
        try:
            text = self._file.read_text(encoding="utf-8")
            some = next(line for line in text.splitlines() if line.startswith("some "))
            return int(some.rpartition("total=")[2]) / _MICROSECONDS
        except (OSError, ValueError, StopIteration):
            return None


def shown_cpu_pressure(percent: float | None) -> str:
    return "unknown" if percent is None else f"{percent:.0f}%"


__all__ = ["CpuPressure", "shown_cpu_pressure"]
