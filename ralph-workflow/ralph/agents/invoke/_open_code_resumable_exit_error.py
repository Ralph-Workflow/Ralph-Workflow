from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.agents.invoke._agent_invocation_error import AgentInvocationError

if TYPE_CHECKING:
    from ralph.agents.answer_cut_off import AnswerCutOff


class OpenCodeResumableExitError(AgentInvocationError):
    __slots__ = (
        "elapsed_seconds",
        "last_evidence_summary",
        "last_observed_tool_call",
        "resumable_session_id",
        "transcript_tail",
    )

    def __init__(
        self,
        agent_name: str,
        session_id: str | None = None,
        *,
        last_observed_tool_call: str | None = None,
        last_evidence_summary: str | None = None,
        elapsed_seconds: float | None = None,
        transcript_tail: tuple[str, ...] = (),
        returncode: int = 0,
        issuer: str | None = None,
        cut_off: AnswerCutOff | None = None,
    ) -> None:
        self.resumable_session_id = session_id
        self.last_observed_tool_call = last_observed_tool_call
        self.last_evidence_summary = last_evidence_summary
        self.elapsed_seconds = elapsed_seconds
        self.transcript_tail = transcript_tail
        base_message = (
            "agent session exited without required completion evidence "
            "(completion sentinel missing, or required artifact receipt missing)"
        )
        if cut_off is not None:
            base_message = f"{base_message}: {cut_off.text}"
        diagnostic_suffix_parts: list[str] = []
        if last_observed_tool_call is not None:
            diagnostic_suffix_parts.append(f"last_tool_call={last_observed_tool_call}")
        if elapsed_seconds is not None:
            diagnostic_suffix_parts.append(f"elapsed={round(elapsed_seconds, 1)}s")
        if diagnostic_suffix_parts:
            full_message = base_message + " [" + ", ".join(diagnostic_suffix_parts) + "]"
        else:
            full_message = base_message
        super().__init__(agent_name, returncode, full_message, issuer=issuer)


__all__ = ["OpenCodeResumableExitError"]
