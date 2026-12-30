from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ralph.pipeline import PipelineEvent, PipelineState, reduce
from ralph.pipeline.commit_executor import set_last_commit_error
from ralph.pipeline.reducer import DIRTY_WORKTREE_FAILURE_ENCODING
from ralph.policy.models import PhaseDefinition, PhaseTransition, PipelinePolicy, RecoveryPolicy

if TYPE_CHECKING:
    from ralph.pipeline.effects import Effect

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_non_dirty_tree_commit_failure_routes_to_terminal_failure (renamed)": (
        "a commit error that names no known git state may pass, so it no longer ends the run "
        "at once; renamed to test_non_dirty_tree_commit_failure_is_retried_in_place_and_then_ends, "
        "which still requires the terminal failure once the retries are used up"
    ),
    "test_non_dirty_tree_commit_failure_is_retried_in_place_and_then_ends": (
        "the same reason and policy, now checked for the first try and for the last one"
    ),
}


def _commit_failure_policy() -> PipelinePolicy:
    return PipelinePolicy(
        entry_phase="development_commit",
        terminal_phase="failed_terminal",
        phases={
            "development_commit": PhaseDefinition(
                drain="development_commit",
                role="commit",
                transitions=PhaseTransition(on_success="failed_terminal"),
            ),
            "development_commit_review": PhaseDefinition(
                drain="development_commit_review",
                role="commit_review",
                transitions=PhaseTransition(on_success="development_commit"),
            ),
            "failed_terminal": PhaseDefinition(
                drain="failed_terminal",
                role="terminal",
                terminal_outcome="failure",
                transitions=PhaseTransition(on_success="failed_terminal"),
            ),
        },
        recovery=RecoveryPolicy(failed_route="failed_terminal"),
    )


def _reduce_commit_failure(
    reason: str,
    policy: PipelinePolicy,
    *,
    recovery_epoch: int = 0,
) -> tuple[PipelineState, list[Effect]]:
    set_last_commit_error(reason)
    try:
        return reduce(
            PipelineState(phase="development_commit", recovery_epoch=recovery_epoch),
            PipelineEvent.COMMIT_FAILURE,
            policy,
        )
    finally:
        set_last_commit_error(None)


class TestDirtyWorktreeFailureEncoding:
    def test_constant_value_is_pinned(self) -> None:
        assert DIRTY_WORKTREE_FAILURE_ENCODING == "worktree not clean"

    def test_constant_is_lowercase_words_only(self) -> None:
        assert re.fullmatch(r"[a-z][a-z ]*[a-z]", DIRTY_WORKTREE_FAILURE_ENCODING)

    def test_dirty_tree_commit_failure_routes_to_automated_recovery(self) -> None:
        policy = _commit_failure_policy()
        reason = DIRTY_WORKTREE_FAILURE_ENCODING

        next_state, effects = _reduce_commit_failure(reason, policy)

        assert next_state.phase == "development_commit_review"
        assert next_state.last_error == reason
        assert next_state.pending_cycle_outcome is None
        assert effects == []

    def test_non_dirty_tree_commit_failure_is_retried_in_place_and_then_ends(self) -> None:
        policy = _commit_failure_policy()
        reason = "merge failed; see operator log for details"

        next_state, effects = _reduce_commit_failure(reason, policy)

        assert next_state.phase == "development_commit"
        assert next_state.last_error == reason
        assert next_state.last_retry_delay_ms > 0
        assert next_state.pending_cycle_outcome is None
        assert effects == []

        last_state, effects = _reduce_commit_failure(reason, policy, recovery_epoch=3)

        assert last_state.phase == policy.recovery.failed_route
        assert (last_state.last_error or "").startswith(reason)
        assert last_state.pending_cycle_outcome is None
        assert effects == []

    def test_encoding_matches_as_substring_of_canonical_deferral_reason(self) -> None:
        canonical = "worktree not clean; uncommitted tracked changes deferred catch-up integration"
        assert DIRTY_WORKTREE_FAILURE_ENCODING in canonical
