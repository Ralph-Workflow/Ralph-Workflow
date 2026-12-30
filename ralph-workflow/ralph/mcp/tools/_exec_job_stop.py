from __future__ import annotations

import contextlib
import os
from typing import TYPE_CHECKING

import ralph.timeout_defaults as td
from ralph.process.manager import ProcessTerminationIssuer
from ralph.process.manager._git_termination import session_pids

if TYPE_CHECKING:
    from ralph.mcp.tools._exec_jobs import KillCause, _ActiveJob
    from ralph.process.manager import ProcessManager
    from ralph.process.manager._managed_process import ManagedProcess


def kill_issuer_for_cause(cause: KillCause | None) -> ProcessTerminationIssuer:
    if cause is None:
        return ProcessTerminationIssuer.OPERATOR
    if cause in {"session_end", "restart_lost"}:
        return ProcessTerminationIssuer.MCP_SHUTDOWN
    return ProcessTerminationIssuer.TOOL_TIMEOUT


def processes_left_behind(handle: ManagedProcess | None) -> int:
    if handle is None:
        return 0
    with contextlib.suppress(Exception):
        return len([pid for pid in session_pids(handle.record.pgid) if pid != handle.pid])
    return 0


def stop_escaped_groups(pm: ProcessManager, handle: ManagedProcess) -> None:
    groups: set[int] = set()
    for pid in session_pids(handle.record.pgid):
        with contextlib.suppress(OSError):
            groups.add(os.getpgid(pid))
    for pgid in groups - {handle.record.pgid}:
        pm.cleanup_orphans(pgid)


def idle_unpolled_s(job: _ActiveJob) -> float:
    return job.idle_unpolled_s


def was_sampled_recently(job: _ActiveJob, now: float) -> bool:
    return now - job.last_sample_time <= td.EXEC_LIVENESS_EVIDENCE_WINDOW_S


def idle_unpolled_limit_s(job: _ActiveJob) -> float:
    return td.EXEC_JOB_ABANDON_S if job.max_runtime_ms is None else td.EXEC_JOB_UNPOLLED_MAX_S


def chargeable_idle_s(job: _ActiveJob, now: float) -> float:
    if job.max_runtime_ms is None:
        return float("inf")
    return max(0.0, now - job.last_wait_time - td.EXEC_JOB_ABANDON_S)


def is_abandoned(job: _ActiveJob, now: float) -> bool:
    if job.idle_unpolled_s >= idle_unpolled_limit_s(job):
        return True
    return job.max_runtime_ms is None and now - job.last_wait_time >= td.EXEC_JOB_UNPOLLED_MAX_S


def idle_stop_cause(job: _ActiveJob, now: float) -> KillCause | None:
    if is_abandoned(job, now):
        return "abandoned"
    if job.stall_integrator.should_kill(job.timeout_ms / 1000.0):
        return "stalled"
    if job.suspicion_clock.streak_s >= td.EXEC_NO_PROGRESS_WINDOW_S:
        return "no_progress"
    return None
