from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

from ralph.mcp.server.exec_sse_streaming import get_current_progress_subscription
from ralph.mcp.tools._exec_completed_process import _CompletedProcessAdapter, result_head
from ralph.mcp.tools._exec_execution_error import ExecutionError
from ralph.mcp.tools._exec_git_verbs import refused_git_command
from ralph.mcp.tools._exec_job_limit import limit_kill_lines, parse_exec_max_runtime
from ralph.mcp.tools._exec_job_output import job_snapshot_payload
from ralph.mcp.tools._exec_job_text import stopped_background_note
from ralph.mcp.tools._exec_job_tools import get_exec_job_registry
from ralph.mcp.tools._exec_jobs import (
    ExecJobError,
    ExecJobRegistry,
    JobSnapshot,
    serialize_liveness_verdict,
)
from ralph.mcp.tools._exec_output_spill import format_or_spill
from ralph.mcp.tools._exec_safety import refuse_denied_parts
from ralph.mcp.tools._exec_vcs_scanner import (
    _VCS_COMMANDS,
    check_version_control,
    exec_usage_hints,
    find_vcs_usage_in_scripts,
    search_found_nothing,
)
from ralph.mcp.tools.coordination import (
    CapabilityDeniedError,
    CoordinationSessionLike,
    InvalidParamsError,
    ToolContent,
    ToolResult,
    require_capability,
)
from ralph.mcp.tools.exec import (
    _shell_command_segments,
    parse_exec_timeout,
    requested_directory,
    resolve_spill_dir,
    run_command,
    segments_the_shell_runs,
)
from ralph.timeout_defaults import EXEC_SLOT_WAIT_MS, EXEC_SOFT_REPLY_BUDGET_MS

_DEFAULT_RUN_COMMAND = run_command

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ralph.mcp.tools._exec_directory import ExecDirectory
    from ralph.mcp.tools._exec_run_deps import ExecRunDeps

PROCESS_EXEC_UNBOUNDED_CAPABILITY: Final = "ProcessExecUnbounded"


def _enforce_vcs_blacklist(command: str, directory: ExecDirectory) -> str | None:
    segments = segments_the_shell_runs(command)

    def check_part(part_command: str, part_args: list[str]) -> None:
        reason = check_version_control(part_command, part_args)
        if reason is not None:
            raise CapabilityDeniedError(f"Command '{part_command}': {reason}")

    refuse_denied_parts(segments, check_part)
    refused = refused_git_command(command, directory)
    if refused is not None:
        raise CapabilityDeniedError(refused)
    script_hit = find_vcs_usage_in_scripts(segments, directory.path)
    if script_hit is None:
        return None
    script, _word = script_hit
    return f"Warning: script '{script}' contains version-control commands"


def handle_unsafe_exec(
    session: CoordinationSessionLike,
    workspace: object,
    params: Mapping[str, object],
    deps: ExecRunDeps | None = None,
    *,
    registry: ExecJobRegistry | None = None,
) -> ToolResult:
    require_capability(session, PROCESS_EXEC_UNBOUNDED_CAPABILITY, "Unsafe command execution")

    command_value = params.get("command")
    if not isinstance(command_value, str) or not command_value.strip():
        raise InvalidParamsError("'command' must be a non-empty string")

    command = command_value.strip()
    if "\x00" in command:
        raise InvalidParamsError("'command' must not contain an embedded NUL")
    background_note: str | None = None
    job_output: Mapping[str, object] | None = None
    directory = requested_directory(workspace, params, deps)
    script_warning = _enforce_vcs_blacklist(command, directory)

    timeout_ms = parse_exec_timeout(params)

    if (deps is not None and deps.runner is not None) or run_command is not _DEFAULT_RUN_COMMAND:
        try:
            output = run_command("sh", ["-c", command], directory.path, timeout_ms, deps=deps)
        except ExecutionError as exc:
            if not exc.timed_out:
                raise
            return ToolResult(
                content=[ToolContent.text_content(str(exc))],
                is_error=True,
            )
    else:
        effective_registry = (
            registry
            if registry is not None
            else get_exec_job_registry(
                process_manager=deps.process_manager if deps else None,
            )
        )
        failed = f"Failed to execute '{command}'{directory.suffix}"
        max_runtime_ms = parse_exec_max_runtime(params)
        current_sub = get_current_progress_subscription()
        try:
            job_id = effective_registry.start(
                ["sh", "-c", command],
                cwd=str(directory.path),
                workspace_root=str(directory.root),
                timeout_ms=timeout_ms,
                max_runtime_ms=max_runtime_ms,
                capability=PROCESS_EXEC_UNBOUNDED_CAPABILITY,
                progress=current_sub,
                slot_wait_ms=EXEC_SLOT_WAIT_MS,
                spill_dir=resolve_spill_dir(workspace, deps),
            )
            res = effective_registry.wait(
                job_id,
                wait_ms=EXEC_SOFT_REPLY_BUDGET_MS,
                capability=PROCESS_EXEC_UNBOUNDED_CAPABILITY,
                progress=current_sub,
            )
        except ExecJobError as exc:
            raise ExecutionError(f"{failed}: {exc}") from exc
        except Exception as exc:
            raise ExecutionError(f"{failed}: {exc}") from exc

        if isinstance(res, JobSnapshot):
            return ToolResult(
                content=[ToolContent.json_content(job_snapshot_payload(res))],
                is_error=False,
            )

        if res.kill_cause is not None:
            verdict_dict = serialize_liveness_verdict(res.verdict)
            verdict_str = json.dumps(verdict_dict) if verdict_dict is not None else None
            kill_exc = ExecutionError(
                f"{failed}: job {res.job_id} terminated ({res.kill_cause})",
                timed_out=True,
                timeout_ms=timeout_ms,
                timeout_cause=res.kill_cause,
                elapsed_ms=int(res.elapsed_s * 1000),
                ceiling_ms=res.ceiling_ms,
                job_id=res.job_id,
                partial_output=str(res.output.get("preview", "")) or None,
                diagnostics=verdict_str,
                limit_lines=limit_kill_lines(res),
            )
            return ToolResult(
                content=[ToolContent.text_content(str(kill_exc))],
                is_error=True,
            )

        job_output = res.output
        output = _CompletedProcessAdapter.from_job(job_output, res.returncode)
        background_note = stopped_background_note(res)

    stdout = output.stdout.decode("utf-8", errors="replace")
    stderr = output.stderr.decode("utf-8", errors="replace")
    segments = _shell_command_segments(command)
    found_nothing = search_found_nothing(segments, output.returncode, output.stderr)
    head = result_head(command, directory.label, output.returncode, found_nothing=found_nothing)
    text = f"{head}\n\nStdout:\n{stdout}\n\nStderr:\n{stderr}"
    hints = exec_usage_hints(segments, session)
    if script_warning is not None:
        hints.insert(0, script_warning)
    if background_note is not None:
        hints.insert(0, background_note)
    if hints:
        text = f"{text}\n\n" + "\n\n".join(hints)
    return format_or_spill(
        text,
        returncode=output.returncode,
        truncated=output.truncated,
        found_nothing=found_nothing,
        job_output=job_output,
        spill_dir=resolve_spill_dir(workspace, deps),
    )


__all__ = [
    "PROCESS_EXEC_UNBOUNDED_CAPABILITY",
    "_VCS_COMMANDS",
    "handle_unsafe_exec",
]
