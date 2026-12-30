from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    import psutil

    from ralph.process.manager._liveness_sampler import _LivenessProc


class PsutilLivenessProc:
    __slots__ = ("_proc",)

    def __init__(self, proc: psutil.Process) -> None:
        self._proc = proc

    @property
    def pid(self) -> int:
        return self._proc.pid

    def children(self, *, recursive: bool = False) -> Sequence[_LivenessProc]:
        return [PsutilLivenessProc(c) for c in self._proc.children(recursive=recursive)]

    def cpu_times(self) -> object:
        return self._proc.cpu_times()

    def io_counters(self) -> object:
        if sys.platform != "darwin":
            return self._proc.io_counters()
        raise AttributeError("psutil does not provide io_counters on macOS")

    def num_ctx_switches(self) -> object:
        return self._proc.num_ctx_switches()

    def create_time(self) -> float:
        return self._proc.create_time()
