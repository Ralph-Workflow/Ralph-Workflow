from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ralph.pipeline.state import PipelineState
    from ralph.policy.models import PipelinePolicy


def analysis_was_not_needed(
    before: PipelineState, after: PipelineState, policy: PipelinePolicy
) -> bool:
    left = policy.phases.get(before.phase)
    if left is None or left.role != "commit" or before.post_commit_phase_override is not None:
        return False
    if (
        after.cycle_timebox_redirects != before.cycle_timebox_redirects
        or after.dev_timebox_redirect_reason != before.dev_timebox_redirect_reason
    ):
        return False
    passed_by = policy.phases.get(left.transitions.on_success)
    return (
        passed_by is not None
        and passed_by.invocation_gate is not None
        and after.phase == passed_by.transitions.on_success
    )


__all__ = ["analysis_was_not_needed"]
