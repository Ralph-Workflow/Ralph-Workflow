from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

import ralph.timeout_defaults as td
from ralph.mcp.artifacts.policy_outcomes import is_policy_approved
from ralph.mcp.explore._narrowing import is_int_or_float
from ralph.mcp.protocol._mcp_capability import McpCapability
from ralph.mcp.server.exec_sse_streaming import get_current_progress_subscription
from ralph.mcp.tools._exec_execution_error import ExecutionError
from ralph.mcp.tools._exec_job_default_registry import (
    get_exec_job_registry as _get_exec_job_registry_from_jobs,
)
from ralph.mcp.tools._exec_job_default_registry import (
    reset_exec_job_registry as _reset_exec_job_registry_from_jobs,
)
from ralph.mcp.tools._exec_job_default_registry import (
    set_exec_job_registry as _set_exec_job_registry_from_jobs,
)
from ralph.mcp.tools._exec_job_limit import limit_kill_lines, parse_exec_max_runtime
from ralph.mcp.tools._exec_job_output import job_snapshot_payload, reply_output
from ralph.mcp.tools._exec_job_text import directory_entry, stopped_background_note
from ralph.mcp.tools._exec_jobs import (
    ExecJobError,
    ExecJobRegistry,
    JobResult,
    JobSnapshot,
    serialize_liveness_verdict,
)
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client
from ralph.mcp.tools.coordination import (
    CoordinationSessionLike,
    InvalidParamsError,
    ToolContent,
    ToolResult,
    require_capability,
)
from ralph.timeout_defaults import EXEC_SOFT_REPLY_BUDGET_MS

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from ralph.process.manager import ProcessManager

EXEC_WAIT_TOOL: Final[str] = "exec_wait"
EXEC_CANCEL_TOOL: Final[str] = "exec_cancel"

PROCESS_EXEC_BOUNDED_CAPABILITY: Final[str] = McpCapability.PROCESS_EXEC_BOUNDED.value
PROCESS_EXEC_UNBOUNDED_CAPABILITY: Final[str] = McpCapability.PROCESS_EXEC_UNBOUNDED.value


def get_exec_job_registry(
    *,
    process_manager: ProcessManager | None = None,
    clock: Callable[[], float] | None = None,
    sample_interval_s: float = td.EXEC_LIVENESS_SAMPLE_INTERVAL_S,
) -> ExecJobRegistry:
    del sample_interval_s
    return _get_exec_job_registry_from_jobs(
        process_manager=process_manager,
        clock=clock,
    )


def set_exec_job_registry(registry: ExecJobRegistry | None) -> None:
    _set_exec_job_registry_from_jobs(registry)


def reset_exec_job_registry() -> None:
    _reset_exec_job_registry_from_jobs()


def _resolve_session_capability_for_job(
    session: CoordinationSessionLike,
    registry: ExecJobRegistry,
    job_id: str,
    action: str,
) -> str:
    has_bounded = is_policy_approved(session.check_capability(PROCESS_EXEC_BOUNDED_CAPABILITY))
    has_unbounded = is_policy_approved(session.check_capability(PROCESS_EXEC_UNBOUNDED_CAPABILITY))

    if not has_bounded and not has_unbounded:
        require_capability(session, PROCESS_EXEC_BOUNDED_CAPABILITY, action)

    if has_bounded and not has_unbounded:
        return PROCESS_EXEC_BOUNDED_CAPABILITY
    if has_unbounded and not has_bounded:
        return PROCESS_EXEC_UNBOUNDED_CAPABILITY

    with registry._lock:
        if job_id in registry._running_jobs:
            return registry._running_jobs[job_id].capability
        if job_id in registry._finished_capabilities:
            return registry._finished_capabilities[job_id]

    return PROCESS_EXEC_BOUNDED_CAPABILITY


_REDELIVERED_TAIL_CHARS: Final[int] = 1000
_REDELIVERED_INSTRUCTION: Final[str] = (
    "This job already finished and an earlier exec_wait returned its full result. "
    "Do not call exec_wait for this job again; continue from the result."
)


def _redelivered_result(res: JobResult) -> ToolResult:
    combined = f"{res.output.get('stdout', '')}{res.output.get('stderr', '')}"
    payload: dict[str, object] = {
        "job_id": res.job_id,
        "running": False,
        "returncode": res.returncode,
        "kill_cause": res.kill_cause,
        "cancelled": res.cancelled,
        "elapsed_s": res.elapsed_s,
        "output_tail": combined[-_REDELIVERED_TAIL_CHARS:],
        "instruction": name_tools_for_connected_client(_REDELIVERED_INSTRUCTION),
    }
    failed = res.kill_cause is not None or res.returncode not in (None, 0)
    return ToolResult(content=[ToolContent.json_content(payload)], is_error=failed)


def handle_exec_wait(
    session: CoordinationSessionLike,
    workspace: object,
    params: Mapping[str, object],
    *,
    registry: ExecJobRegistry | None = None,
) -> ToolResult:
    del workspace
    job_id = params.get("job_id")
    if not isinstance(job_id, str) or not job_id.strip():
        raise InvalidParamsError("'job_id' must be a non-empty string")

    wait_ms_raw = params.get("wait_ms", EXEC_SOFT_REPLY_BUDGET_MS)
    if is_int_or_float(wait_ms_raw) and wait_ms_raw > 0:
        wait_ms = min(int(wait_ms_raw), EXEC_SOFT_REPLY_BUDGET_MS)
    else:
        wait_ms = EXEC_SOFT_REPLY_BUDGET_MS

    reg = registry if registry is not None else get_exec_job_registry()
    eff_cap = _resolve_session_capability_for_job(session, reg, job_id, "Exec job wait")
    current_sub = get_current_progress_subscription()

    limit_change: str | None = None
    try:
        if (max_runtime_ms := parse_exec_max_runtime(params)) is not None:
            limit_change = reg.extend(job_id, max_runtime_ms=max_runtime_ms, capability=eff_cap)
        res = reg.wait(job_id, wait_ms=wait_ms, capability=eff_cap, progress=current_sub)
    except ExecJobError as exc:
        return ToolResult(content=[ToolContent.text_content(str(exc))], is_error=True)

    if isinstance(res, JobSnapshot):
        payload = job_snapshot_payload(res)
        if limit_change is not None:
            payload["limit_change"] = limit_change
        return ToolResult(content=[ToolContent.json_content(payload)], is_error=False)

    if res.redelivered:
        return _redelivered_result(res)

    if res.kill_cause is not None:
        verdict_dict = serialize_liveness_verdict(res.verdict)
        verdict_str = json.dumps(verdict_dict) if verdict_dict is not None else None
        exec_err = ExecutionError(
            f"Job {job_id} terminated: {res.kill_cause}",
            timed_out=True,
            timeout_cause=res.kill_cause,
            elapsed_ms=int(res.elapsed_s * 1000),
            ceiling_ms=res.ceiling_ms,
            job_id=job_id,
            partial_output=str(res.output.get("preview", "")) or None,
            diagnostics=verdict_str,
            limit_lines=limit_kill_lines(res),
        )
        return ToolResult(content=[ToolContent.text_content(str(exec_err))], is_error=True)

    if res.cancelled:
        cancel_payload: dict[str, object] = {
            "job_id": res.job_id,
            "cancelled": True,
            "elapsed_s": res.elapsed_s,
            "returncode": res.returncode,
            "output": reply_output(res.output),
        }
        return ToolResult(content=[ToolContent.json_content(cancel_payload)], is_error=False)

    final_payload: dict[str, object] = {
        "job_id": res.job_id,
        "running": False,
        "returncode": res.returncode,
        "elapsed_s": res.elapsed_s,
        "output": reply_output(res.output),
        "verdict": serialize_liveness_verdict(res.verdict),
        **directory_entry(res),
    }
    background_note = stopped_background_note(res)
    if background_note is not None:
        final_payload["note"] = background_note
    is_error = res.returncode is not None and res.returncode != 0
    return ToolResult(content=[ToolContent.json_content(final_payload)], is_error=is_error)


def handle_exec_cancel(
    session: CoordinationSessionLike,
    workspace: object,
    params: Mapping[str, object],
    *,
    registry: ExecJobRegistry | None = None,
) -> ToolResult:
    del workspace
    job_id = params.get("job_id")
    if not isinstance(job_id, str) or not job_id.strip():
        raise InvalidParamsError("'job_id' must be a non-empty string")

    reg = registry if registry is not None else get_exec_job_registry()
    eff_cap = _resolve_session_capability_for_job(session, reg, job_id, "Exec job cancellation")

    try:
        res = reg.cancel(job_id, capability=eff_cap)
    except ExecJobError as exc:
        return ToolResult(content=[ToolContent.text_content(str(exc))], is_error=True)

    if isinstance(res, JobSnapshot):
        return ToolResult(
            content=[ToolContent.json_content(job_snapshot_payload(res))],
            is_error=False,
        )

    cancel_payload: dict[str, object] = {
        "job_id": res.job_id,
        "cancelled": True,
        "elapsed_s": res.elapsed_s,
        "returncode": res.returncode,
        "output": reply_output(res.output),
    }
    return ToolResult(content=[ToolContent.json_content(cancel_payload)], is_error=False)


__all__ = [
    "EXEC_CANCEL_TOOL",
    "EXEC_WAIT_TOOL",
    "get_exec_job_registry",
    "handle_exec_cancel",
    "handle_exec_wait",
    "reset_exec_job_registry",
]
