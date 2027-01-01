from __future__ import annotations

from typing import TYPE_CHECKING, cast

from ralph.agents.idle_watchdog import WatchdogFireReason
from ralph.agents.invoke._completion_termination import AttemptEnded

if TYPE_CHECKING:
    from collections.abc import Mapping


def waiting_limit_message(timeout_seconds: float, diagnostic: Mapping[str, object] | None) -> str:
    facts = diagnostic or {}
    awaited = (
        "the model or a tool call"
        if facts.get("only_a_step_is_open") is True
        else "its background work"
    )
    message = f"Agent waited for {awaited} without producing output for {timeout_seconds:.0f}s"
    if not facts:
        return message
    return (
        f"{message} (cumulative={facts.get('cumulative', '?')}s,"
        f" scoped_child_active={facts.get('scoped_child_active', '?')},"
        f" oldest_child_seconds={facts.get('oldest_child_seconds', '?')}s,"
        f" workspace_event_delta={facts.get('workspace_event_delta', '?')},"
        f" lifecycle_only_activity={facts.get('lifecycle_only_activity', '?')})"
    )


def no_output_message(timeout_seconds: float, diagnostic: Mapping[str, object] | None) -> str:
    message = f"Agent produced no output for {timeout_seconds:.0f}s"
    snapshot = (diagnostic or {}).get("watchdog_snapshot")
    if not isinstance(snapshot, dict) or "open_command" not in snapshot:
        return message
    facts = cast("dict[str, object]", snapshot)
    return (
        f"{message}; its command `{facts['open_command']}` started"
        f" {facts.get('open_command_seconds')}s before the stop and had not reported its end"
    )


class _IdleStreamTimeoutError(AttemptEnded, RuntimeError):
    __slots__ = (
        "diagnostic",
        "reason",
        "timeout_seconds",
    )

    def __init__(
        self,
        timeout_seconds: float,
        reason: WatchdogFireReason,
        *,
        diagnostic: dict[str, str | int | float | bool | list[object]] | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.reason = reason
        self.diagnostic = diagnostic
        if reason == WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG:
            msg = waiting_limit_message(timeout_seconds, diagnostic)
        elif reason == WatchdogFireReason.SESSION_CEILING_EXCEEDED:
            duration = f"{timeout_seconds:.0f}s"
            msg = f"Agent exceeded max session wall-clock of {duration}"
        elif reason == WatchdogFireReason.PROCESS_EXIT_HANG:
            duration = f"{timeout_seconds:.0f}s"
            msg = f"Agent subprocess closed stdout but did not exit within {duration}"
        elif reason == WatchdogFireReason.STALLED_AFTER_TOOL_RESULT:
            duration = f"{timeout_seconds:.0f}s"
            tool_name = diagnostic.get("last_tool_name", "tool") if diagnostic else "tool"
            msg = (
                f"Agent produced no follow-up output for {duration} after receiving a tool result"
                f" (last_tool={tool_name})"
            )
        elif reason == WatchdogFireReason.REPEATED_ERROR_LOOP:
            fingerprint = diagnostic.get("error_fingerprint") if diagnostic else None
            detail = f" (last error: {fingerprint})" if fingerprint else ""
            msg = (
                "Agent repeated the same error without making forward progress"
                f"{detail}; aborting the retry loop"
            )
        elif reason == WatchdogFireReason.REPEATED_IDENTICAL_TOOL_CALL:
            tool_name = diagnostic.get("tool_name", "tool") if diagnostic else "tool"
            args_preview = diagnostic.get("tool_args_preview") if diagnostic else None
            detail = f" args={args_preview}" if args_preview else ""
            msg = (
                f"Agent repeated the same {tool_name} tool call{detail} without making"
                " forward progress; aborting the identical-tool-call loop"
            )
        elif reason == WatchdogFireReason.NO_PROGRESS_QUIET:
            duration = f"{timeout_seconds:.0f}s"
            msg = (
                "Agent produced no output and only stale-progress children "
                f"for {duration} (no_progress_quiet trip)"
            )
        else:
            msg = no_output_message(timeout_seconds, diagnostic)
        super().__init__(msg)


__all__ = ["_IdleStreamTimeoutError", "no_output_message", "waiting_limit_message"]
