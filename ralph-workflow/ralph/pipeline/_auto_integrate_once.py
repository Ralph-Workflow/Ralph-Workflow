from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ralph.git.merge import is_ancestor
from ralph.pipeline import _dirty_landing as dirty_landing
from ralph.pipeline import _terminal_emitter as terminal_emitter
from ralph.pipeline._commit_completion_authority import complete_commit
from ralph.pipeline._commits_a_landing_lacks import with_stops_noted_meanwhile
from ralph.pipeline._target_reconciliation_handoff import scheduled_landing
from ralph.pipeline.advisory_gate import run_advisory_publication_gate
from ralph.pipeline.auto_integrate_context import current_branch_or_detached_marker, record_refresh
from ralph.pipeline.auto_integrate_ff import is_retryable_fast_forward_failure
from ralph.pipeline.auto_integrate_outcome import record_skip as _record_skip
from ralph.pipeline.auto_integrate_rebase_merge import with_skip_reason
from ralph.pipeline.auto_integrate_record import (
    START_INTEGRATING,
    IntegrationRecord,
    RecordReadOutcomeDisposition,
)
from ralph.pipeline.auto_integrate_remote_sync import (
    reconcile_after_rejected_push,
)
from ralph.pipeline.auto_integrate_terminal import (
    verify_and_cleanup_backup as _verify_and_cleanup_backup,
)
from ralph.pipeline.gate_ending import GateEnding
from ralph.pipeline.integration_actions import (
    current_agent_runner,
    current_git_ops,
    default_git_ops,
    install_executors,
    reset_executors,
)
from ralph.pipeline.landing_past_checkout import (
    LandedPastCheckout,
    land_past_checkout,
    newer_remote_target,
    release_pushed_landing,
)
from ralph.pipeline.publication_gate import commit_tree

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.config.models import UnifiedConfig
    from ralph.display.parallel_display import ParallelDisplay
    from ralph.pipeline._auto_integrate_reclaim import ReclaimResult
    from ralph.pipeline.auto_integrate_resolve import ConflictResolver
    from ralph.pipeline.conflict_resolution import RebaseStopResolver
    from ralph.pipeline.integration_actions import Clock
    from ralph.pipeline.rebase_state import RebaseState
    from ralph.pipeline.resolution_outcome import StopResolutionOutcome

__all__ = [
    "_integrate_once",
    "_integrate_once_owned",
    "_reintegrate_after_remote_reconcile",
]


def _reintegrate_after_remote_reconcile(
    config: UnifiedConfig,
    root: Path,
    target: str,
    conflict_resolver: ConflictResolver | None,
    *,
    refresh: str | None,
    rebase_stop_resolver: RebaseStopResolver | None,
    display: ParallelDisplay | None,
) -> bool:
    record, retry = _integrate_once_owned(
        config,
        root,
        target,
        conflict_resolver,
        refresh=refresh,
        rebase_stop_resolver=rebase_stop_resolver,
        display=display,
        publish=False,
        owned_record=scheduled_landing(root, target),
    )
    return record is not None and record.fast_forwarded and not retry


def _integrate_once(
    config: UnifiedConfig,
    root: Path,
    target: str,
    conflict_resolver: ConflictResolver | None,
    *,
    prefer_merge: bool = False,
    refresh: str | None = None,
    rebase_stop_resolver: RebaseStopResolver | None = None,
    display: ParallelDisplay | None = None,
    publish: bool = True,
    require_in_sync: bool = False,
    clock: Clock | None = None,
) -> tuple[RebaseState | None, bool]:
    from ralph.pipeline import auto_integrate as _ai

    clock_token = install_executors(clock=clock)
    try:
        with _ai.integration_transaction(root) as outcome:
            if not outcome.acquired:
                return _record_skip(
                    reason=outcome.describe("integration already running in this worktree"),
                    target=target,
                ), False
            return _integrate_once_owned(
                config,
                root,
                target,
                conflict_resolver,
                prefer_merge=prefer_merge,
                refresh=refresh,
                rebase_stop_resolver=rebase_stop_resolver,
                display=display,
                publish=publish,
                require_in_sync=require_in_sync,
                owned_record=scheduled_landing(root, target),
            )
    finally:
        reset_executors(clock_token)


@dataclass(frozen=True, slots=True)
class _FastForwardStatus:
    ok: bool
    skip_reason: str


def _parse_ff_status(raw_outcome: object) -> _FastForwardStatus:
    from ralph.pipeline.resolution_outcome import (
        ResolvedOutcome,
        is_stop_resolution_outcome,
        stop_resolution_outcome_reason,
    )

    if isinstance(raw_outcome, ResolvedOutcome):
        ok, skip_reason = True, ""
    elif is_stop_resolution_outcome(raw_outcome):
        ok, skip_reason = False, stop_resolution_outcome_reason(raw_outcome)
    else:
        ok, skip_reason = False, str(raw_outcome)
    return _FastForwardStatus(ok=ok, skip_reason=skip_reason)


def _integrate_with_remote_target(
    config: UnifiedConfig,
    root: Path,
    remote_target: str,
    remote_sha: str,
    attempt_record: IntegrationRecord,
    conflict_resolver: ConflictResolver | None,
    *,
    rebase_stop_resolver: RebaseStopResolver | None,
    display: ParallelDisplay | None,
    waits_for_clean_tree: bool,
) -> str | RebaseState:
    from ralph.pipeline import auto_integrate as _ai

    target = attempt_record.target
    if waits_for_clean_tree:
        return _record_skip(reason=dirty_landing.DIRTY_TREE_REASON, target=target)
    attempt = attempt_record.with_transition(
        START_INTEGRATING,
        phase="integrating",
        pre_feature_sha=_ai.get_head_sha(root),
        pre_target_sha=remote_sha,
        integrated_feature_sha=None,
    )
    _ai._write_record_probe(root, attempt)
    result = _ai._run_rebase_or_merge(
        root,
        remote_target,
        conflict_resolver,
        rebase_stop_resolver=rebase_stop_resolver,
        display=display,
        conflict_resolution_config=config.conflict_resolution,
        git_ops=current_git_ops() if current_git_ops() is not default_git_ops() else None,
        agent_runner=current_agent_runner(),
    )
    if result.short_circuit is not None:
        return result.short_circuit
    integrated = _ai._read_post_integration_head_sha_probe(root, target)
    if integrated is None:
        return _record_skip(reason="post-integration HEAD read failed", target=target)
    _ai.post_attempt_verify(root, expected_head_sha=None, owns_resolution=False)
    _ai._write_record_probe(
        root, complete_commit(attempt, integrated_feature_sha=integrated).record
    )
    return integrated


def _land_past_checkout(
    config: UnifiedConfig,
    root: Path,
    record: RebaseState,
    attempt_record: IntegrationRecord,
    feature_sha: str,
    skip_reason: str,
    conflict_resolver: ConflictResolver | None,
    *,
    rebase_stop_resolver: RebaseStopResolver | None,
    display: ParallelDisplay | None,
    dirty_tree: bool,
    backup_ref: str | None,
    published_tree: str,
) -> RebaseState | None:
    from ralph.pipeline import auto_integrate as _ai

    target = attempt_record.target
    landed = land_past_checkout(
        config,
        root,
        target,
        feature_sha,
        skip_reason,
        lambda remote_target, remote_sha: _integrate_with_remote_target(
            config,
            root,
            remote_target,
            remote_sha,
            attempt_record,
            conflict_resolver,
            rebase_stop_resolver=rebase_stop_resolver,
            display=display,
            waits_for_clean_tree=dirty_tree,
        ),
    )
    if not isinstance(landed, LandedPastCheckout):
        return landed
    _ai._delete_rebase_backup_ref(root, backup_ref)
    release_pushed_landing(root)
    ending = None
    if landed.pushed:
        ending = run_advisory_publication_gate(
            root, landed.commit, published_tree=published_tree, uncommitted_work=dirty_tree
        )
    return landed.recorded_in(record, target).model_copy(
        update={"gate_did_not_run": ending is GateEnding.NOT_RUN}
    )


def _integrate_once_owned(
    config: UnifiedConfig,
    root: Path,
    target: str,
    conflict_resolver: ConflictResolver | None,
    *,
    prefer_merge: bool = False,
    refresh: str | None = None,
    rebase_stop_resolver: RebaseStopResolver | None = None,
    display: ParallelDisplay | None = None,
    publish: bool = True,
    require_in_sync: bool = False,
    owned_record: IntegrationRecord | None = None,
) -> tuple[RebaseState | None, bool]:
    from ralph.pipeline import auto_integrate as _ai

    _ai.post_attempt_verify(root, expected_head_sha=None, owns_resolution=False)
    contained = _ai.contained_land(root, target, require_in_sync=require_in_sync)
    if contained is not None:
        return contained, False
    pre_feature_sha = _ai.get_head_sha(root)
    onto, pre_target_sha = newer_remote_target(config, root, target) or (
        target,
        _ai.branch_sha(root, target),
    )
    dirty_tree = dirty_landing.has_uncommitted_tracked_changes(root)
    rebase_waits = dirty_tree and not is_ancestor(root, onto, pre_feature_sha)
    if rebase_waits:
        dirty_landing.log_rebase_wait(root, target)
    retained = _ai.read_record(root)
    if (
        rebase_waits
        or retained != owned_record
        or _ai.read_record_outcome(root).disposition is RecordReadOutcomeDisposition.UNREADABLE
    ):
        return _record_skip(
            reason=(
                dirty_landing.DIRTY_TREE_REASON
                if rebase_waits
                else "unfinished integration retained for recovery"
            ),
            target=target,
        ), False
    feature_branch = current_branch_or_detached_marker(root)
    attempt_record = (
        owned_record.with_transition(
            START_INTEGRATING,
            phase="integrating",
            pre_feature_sha=pre_feature_sha,
            pre_target_sha=pre_target_sha,
            integrated_feature_sha=None,
            feature_branch=feature_branch,
        ).model_copy(update={"stops_resolved_to_nothing": ()})
        if owned_record is not None
        else IntegrationRecord(
            phase="integrating",
            target=target,
            pre_feature_sha=pre_feature_sha,
            pre_target_sha=pre_target_sha,
            feature_branch=feature_branch,
        )
    )
    _ai._write_record_probe(root, attempt_record)
    backup_ref = _ai._create_rebase_backup_ref(
        root,
        pre_feature_sha,
        attempt_record.owning_worktree or str(root),
    )
    owns_resolution = False
    rebase_result = (
        dirty_landing.fast_forward_only_result()
        if dirty_tree
        else _ai._run_rebase_or_merge(
            root,
            onto,
            conflict_resolver,
            prefer_merge=prefer_merge,
            rebase_stop_resolver=rebase_stop_resolver,
            display=display,
            conflict_resolution_config=config.conflict_resolution,
            git_ops=current_git_ops() if current_git_ops() is not default_git_ops() else None,
            agent_runner=current_agent_runner(),
        )
    )
    if rebase_result.short_circuit is not None:
        if not rebase_result.short_circuit.recovery_record_retained:
            _verify_and_cleanup_backup(root, backup_ref, pre_feature_sha, owns_resolution)
        return record_refresh(rebase_result.short_circuit, refresh), False

    feature_sha = _ai._read_post_integration_head_sha_probe(root, target)
    if feature_sha is None:
        _verify_and_cleanup_backup(root, backup_ref, pre_feature_sha, owns_resolution)
        return record_refresh(
            _record_skip(reason="post-integration HEAD read failed", target=target),
            refresh,
        ), False

    _ai.post_attempt_verify(root, expected_head_sha=None, owns_resolution=False)
    _ai._write_record_probe(
        root,
        with_stops_noted_meanwhile(
            root, complete_commit(attempt_record, integrated_feature_sha=feature_sha).record
        ),
    )

    refresh_outcome = refresh
    from ralph.pipeline.auto_integrate_remote_sync import reclaim_target_worktree_enabled

    reclaim_target_worktree = reclaim_target_worktree_enabled(config)
    reclamation: ReclaimResult | None = None

    def remember_reclamation(result: ReclaimResult) -> None:
        nonlocal reclamation
        reclamation = result

    published_tree = commit_tree(root, onto)
    raw_ff_outcome: StopResolutionOutcome = _ai._fast_forward_target(
        root,
        target,
        feature_sha,
        reclaim_target_worktree=reclaim_target_worktree,
        on_reclaimed=remember_reclamation,
    )
    ff_status = _parse_ff_status(raw_ff_outcome)
    ok, skip_reason = ff_status.ok, ff_status.skip_reason

    _ai.post_attempt_verify(root, expected_head_sha=feature_sha, owns_resolution=False)
    if ok:
        _ai._delete_rebase_backup_ref(root, backup_ref)
        _ai._clear_record(root)

    record = _ai._record_rebase_outcome(
        rebase_outcome=rebase_result.rebase_outcome,
        merge_attempted=rebase_result.merge_attempted,
        merge_outcome=rebase_result.merge_outcome,
        target=target,
    ).model_copy(
        update={
            "last_refresh": refresh_outcome,
            "reclaimed_worktree_path": (
                reclamation.worktree_path if reclamation is not None else None
            ),
            "reclaim_snapshot_ref": reclamation.snapshot_ref if reclamation is not None else None,
            "reclaim_discarded_path_count": (
                reclamation.discarded_path_count if reclamation is not None else 0
            ),
        }
    )
    if not ok:
        landed = (
            _land_past_checkout(
                config,
                root,
                record,
                attempt_record,
                feature_sha,
                skip_reason,
                conflict_resolver,
                rebase_stop_resolver=rebase_stop_resolver,
                display=display,
                dirty_tree=dirty_tree,
                backup_ref=backup_ref,
                published_tree=published_tree,
            )
            if publish
            else None
        )
        if landed is None:
            terminal_emitter.critical(
                "CRITICAL: feature {} did NOT land on '{}': {}; committed work remains on the feature",
                feature_sha,
                target,
                skip_reason,
            )
            record = with_skip_reason(
                record.model_copy(
                    update={
                        "last_reason": skip_reason,
                        "fast_forwarded": False,
                    }
                ),
                rebase_result.skip_reason,
            )
        return landed or record, landed is None and is_retryable_fast_forward_failure(
            raw_ff_outcome
        )
    record = record.model_copy(update={"fast_forwarded": True, "last_reason": None})
    if publish:
        record = _ai.reconcile_remote_publication(
            config,
            root,
            target,
            rebase_stop_resolver=rebase_stop_resolver,
            source_state=record,
        )
        if record.last_push_status == "non_fast_forward":
            record = reconcile_after_rejected_push(
                config,
                root,
                target,
                record,
                rebase_stop_resolver=rebase_stop_resolver,
                reintegrate=lambda: _reintegrate_after_remote_reconcile(
                    config,
                    root,
                    target,
                    conflict_resolver,
                    refresh=refresh_outcome,
                    rebase_stop_resolver=rebase_stop_resolver,
                    display=display,
                ),
            )
    ending = run_advisory_publication_gate(
        root, feature_sha, published_tree=published_tree, uncommitted_work=dirty_tree
    )
    record = record.model_copy(update={"gate_did_not_run": ending is GateEnding.NOT_RUN})
    record = with_skip_reason(record, rebase_result.skip_reason)
    return record, False
