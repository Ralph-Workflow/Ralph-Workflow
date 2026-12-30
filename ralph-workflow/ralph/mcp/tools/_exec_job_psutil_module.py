from __future__ import annotations

from typing import TYPE_CHECKING

import psutil

from ralph.mcp.tools._exec_job_process_view import PsutilLivenessProc

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.process.manager._liveness_sampler import _LivenessProc


class DefaultPsutilModule:
    __slots__ = ("Process",)

    def __init__(self) -> None:
        self.Process: Callable[[int], _LivenessProc] = self._get_process

    def _get_process(self, pid: int) -> _LivenessProc:
        return PsutilLivenessProc(psutil.Process(pid))


DEFAULT_PSUTIL_MODULE = DefaultPsutilModule()
