from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Final

import ralph.timeout_defaults as td
from ralph.mcp.tools._exec_jobs import ExecJobRegistry

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.process.manager import ProcessManager
    from ralph.process.manager._liveness_assessor import LivenessConfig
    from ralph.process.manager._liveness_sampler import _PsutilModuleLike

_DEFAULT_REGISTRY_HOLDER: list[ExecJobRegistry | None] = [None]
_DEFAULT_REGISTRY_LOCK: Final[threading.Lock] = threading.Lock()


def get_exec_job_registry(
    *,
    process_manager: ProcessManager | None = None,
    clock: Callable[[], float] | None = None,
    liveness_config: LivenessConfig | None = None,
    psutil_module: _PsutilModuleLike | None = None,
    sample_interval_s: float = td.EXEC_LIVENESS_SAMPLE_INTERVAL_S,
    spill_dir: Path | None = None,
) -> ExecJobRegistry:
    if _DEFAULT_REGISTRY_HOLDER[0] is None:
        with _DEFAULT_REGISTRY_LOCK:
            if _DEFAULT_REGISTRY_HOLDER[0] is None:
                _DEFAULT_REGISTRY_HOLDER[0] = ExecJobRegistry(
                    process_manager=process_manager,
                    clock=clock,
                    liveness_config=liveness_config,
                    psutil_module=psutil_module,
                    sample_interval_s=sample_interval_s,
                    spill_dir=spill_dir,
                )
    reg = _DEFAULT_REGISTRY_HOLDER[0]
    if reg is None:
        raise RuntimeError("ExecJobRegistry singleton cleared without lock")
    return reg


def set_exec_job_registry(registry: ExecJobRegistry | None) -> None:
    with _DEFAULT_REGISTRY_LOCK:
        _DEFAULT_REGISTRY_HOLDER[0] = registry


def reset_exec_job_registry() -> None:
    set_exec_job_registry(None)


__all__ = ["get_exec_job_registry", "reset_exec_job_registry", "set_exec_job_registry"]
