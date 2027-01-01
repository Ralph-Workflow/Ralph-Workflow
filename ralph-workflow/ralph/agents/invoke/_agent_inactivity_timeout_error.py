from __future__ import annotations

from ralph.agents.idle_watchdog import WatchdogFireReason
from ralph.agents.invoke._agent_invocation_error import AgentInvocationError
from ralph.agents.invoke._fire_reason_issuer import termination_issuer_for_fire_reason
from ralph.agents.invoke._idle_stream_timeout_error import (
    no_output_message,
    waiting_limit_message,
)
from ralph.agents.invoke._inactivity_timeout_opts import InactivityTimeoutOpts


class AgentInactivityTimeoutError(AgentInvocationError):
    __slots__ = (
        "diagnostic",
        "reason",
        "resumable_session_id",
        "runtime_event",
        "session_resume_safe",
        "timeout_seconds",
    )

    def __init__(
        self,
        agent_name: str,
        timeout_seconds: float,
        parsed_output: list[str] | None = None,
        opts: InactivityTimeoutOpts | None = None,
    ) -> None:
        _opts = opts or InactivityTimeoutOpts()
        self.timeout_seconds = timeout_seconds
        self.reason = _opts.reason
        self.diagnostic = dict(_opts.diagnostic) if _opts.diagnostic is not None else {}
        self.session_resume_safe = _opts.session_resume_safe
        self.resumable_session_id = _opts.resumable_session_id
        self.runtime_event = _opts.runtime_event
        if _opts.reason == WatchdogFireReason.OPERATOR_CAP_REACHED:
            duration = f"{timeout_seconds:.0f}s"
            stderr_msg = f"OPERATOR_CAP_REACHED after {duration}; active resolution stopped by configured cap"
        elif _opts.reason == WatchdogFireReason.CONFLICT_INACTIVITY:
            duration = f"{timeout_seconds:.0f}s"
            diagnostic = _opts.diagnostic or {}
            kind = diagnostic.get("last_activity_kind", "none")
            last_at = diagnostic.get("last_activity_at", "never")
            unresolved = diagnostic.get("unresolved_paths", ())
            stderr_msg = (
                f"CONFLICT_INACTIVITY after {duration}; last_activity_kind={kind}; "
                f"last_activity_at={last_at}; unresolved_paths={unresolved}"
            )
        elif _opts.reason == WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG:
            stderr_msg = waiting_limit_message(timeout_seconds, _opts.diagnostic)
        elif _opts.reason == WatchdogFireReason.SESSION_CEILING_EXCEEDED:
            duration = f"{timeout_seconds:.0f}s"
            stderr_msg = f"Agent exceeded max session wall-clock of {duration}"
        elif _opts.reason == WatchdogFireReason.PROCESS_EXIT_HANG:
            duration = f"{timeout_seconds:.0f}s"
            stderr_msg = f"Agent subprocess closed stdout but did not exit within {duration}"
        elif _opts.reason == WatchdogFireReason.STALLED_AFTER_TOOL_RESULT:
            duration = f"{timeout_seconds:.0f}s"
            tool_name = (
                _opts.diagnostic.get("last_tool_name", "tool") if _opts.diagnostic else "tool"
            )
            stderr_msg = (
                f"Agent produced no follow-up output for {duration} after receiving a tool result"
                f" (last_tool={tool_name})"
            )
        elif _opts.reason == WatchdogFireReason.REPEATED_ERROR_LOOP:
            fingerprint = _opts.diagnostic.get("error_fingerprint") if _opts.diagnostic else None
            detail = f" (last error: {fingerprint})" if fingerprint else ""
            stderr_msg = (
                "Agent repeated the same error without making forward progress"
                f"{detail}; aborting the retry loop"
            )
        elif _opts.reason == WatchdogFireReason.REPEATED_IDENTICAL_TOOL_CALL:
            tool_name = _opts.diagnostic.get("tool_name", "tool") if _opts.diagnostic else "tool"
            args_preview = _opts.diagnostic.get("tool_args_preview") if _opts.diagnostic else None
            detail = f" args={args_preview}" if args_preview else ""
            stderr_msg = (
                f"Agent repeated the same {tool_name} tool call{detail} without making"
                " forward progress; aborting the identical-tool-call loop"
            )
        elif _opts.reason == WatchdogFireReason.NO_PROGRESS_QUIET:
            duration = f"{timeout_seconds:.0f}s"
            stderr_msg = (
                "Agent produced no output and only stale-progress children "
                f"for {duration} (no_progress_quiet trip)"
            )
        elif _opts.reason == WatchdogFireReason.NO_OUTPUT_AT_START:
            duration = f"{timeout_seconds:.0f}s"
            stderr_msg = (
                f"Agent produced no output for {duration} (no_output_at_start trip"
                " — invocation never recorded any activity)"
            )
        else:
            stderr_msg = no_output_message(timeout_seconds, _opts.diagnostic)
        super().__init__(
            agent_name,
            -1,
            stderr_msg,
            list(parsed_output) if parsed_output is not None else [],
            failure_origin="watchdog_observation",
            issuer=termination_issuer_for_fire_reason(_opts.reason).value,
        )


__all__ = ["AgentInactivityTimeoutError"]
