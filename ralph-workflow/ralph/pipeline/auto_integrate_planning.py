from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._lock_verdict_memo import lock_verdicts_of_one_tick
from ralph.git.branch_relation import branch_relation
from ralph.git.held_back_files import holding_back_agent_files
from ralph.git.no_longer_ignored import watching_ignored_files
from ralph.git.rebase.rebase_continuation import rebase_in_progress
from ralph.git.resolution_failure_cause import ResolutionFailureCause
from ralph.phases.agent_commit_fold import fold_agent_commits_before_integration
from ralph.pipeline._auto_integrate_once import _integrate_once
from ralph.pipeline._dirty_landing import (
    DIRTY_TREE_REASON,
    lands_without_worktree,
    log_rebase_wait,
)
from ralph.pipeline._planning_obstruction import identify_planning_obstruction
from ralph.pipeline.auto_integrate import auto_integrate_after_commit
from ralph.pipeline.auto_integrate_catchup import resolve_integration_target
from ralph.pipeline.auto_integrate_outcome import record_conflict, record_skip
from ralph.pipeline.auto_integrate_recovery import (
    recover_incomplete_integration,
    recovery_retained_record,
)
from ralph.pipeline.commit_executor import (
    reattach_head_if_detached as _reattach_head_if_detached,
)
from ralph.pipeline.integration_resolution import (
    TreeReadinessAssessment,
    assess_tree_readiness,
    retained_integration_reason,
)
from ralph.pipeline.resolution_outcome import (
    ConfigFailureOutcome,
    NextStrategyOutcome,
    ResolvedOutcome,
    RetryLaterOutcome,
    UnknownOutcome,
    WaitingOutcome,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.config.models import UnifiedConfig
    from ralph.display.parallel_display import ParallelDisplay
    from ralph.pipeline.auto_integrate_resolve import ConflictResolver
    from ralph.pipeline.conflict_resolution import RebaseStopResolver
    from ralph.pipeline.integration_cleanup import PlanningBaseline, ResidueCleanupOutcome
    from ralph.pipeline.rebase_state import RebaseState
    from ralph.recovery.controller import RecoveryController
    from ralph.workspace.scope import WorkspaceScope


PAUSED_REBASE_RECOVERY_PREFERS_MERGE: Final[bool] = True


def capture_pre_planning_baseline(root: Path) -> PlanningBaseline | None:
    from ralph.pipeline.integration_cleanup import (
        RunGitCleanupPort,
        bind_residue_root,
        capture_planning_baseline,
    )

    try:
        bind_residue_root(root)
        return capture_planning_baseline(root, git=RunGitCleanupPort())
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("pre-planning baseline capture failed: {}", exc)
        return None


def resolve_planning_residue(
    root: Path,
    baseline: PlanningBaseline,
    *,
    target: str | None = None,
) -> ResidueCleanupOutcome | None:
    from ralph.pipeline.integration_cleanup import (
        OwnerResidueLedgerPort,
        RunGitCleanupPort,
        bind_residue_root,
        run_residue_cleanup,
    )

    try:
        bind_residue_root(root)
        outcome = run_residue_cleanup(
            root,
            baseline=baseline,
            git=RunGitCleanupPort(),
            ledger=OwnerResidueLedgerPort(),
            target=target,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("planning residue cleanup failed: {}", exc)
        return None
    if outcome.operation_blocked or outcome.operation_unknown:
        _route_blocked_operation(root, outcome, target=target)
    return outcome


def _route_blocked_operation(
    root: Path,
    outcome: ResidueCleanupOutcome,
    *,
    target: str | None,
) -> None:
    from ralph.pipeline._integration_owner_seam import decide_seam_action
    from ralph.pipeline.auto_integrate_record import read_record
    from ralph.pipeline.integration_owner import (
        RecordFactOutcome,
        ladder_rung_for_record_fact_outcome,
    )

    label = "unknown-operation" if outcome.operation_kind is None else outcome.operation_kind.name
    try:
        action = decide_seam_action(root, record=read_record(root), target=target)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("planning residue: operation-ladder routing unreadable: {}", exc)
        return
    if isinstance(action, RecordFactOutcome):
        rung = ladder_rung_for_record_fact_outcome(action)
        logger.warning(
            "planning residue cleanup deferred: git {} in progress; durable record "
            "facts failed closed ({}); preserving the work to backup refs and "
            "escalating through cleanup-ladder rung {}",
            label,
            action.value,
            rung.name.lower(),
        )
        return
    logger.warning(
        "planning residue cleanup deferred: git {} in progress; the operation ladder "
        "routes through the owner seam: {}",
        label,
        action.name,
    )


@lock_verdicts_of_one_tick()
def integrate_before_planning(
    config: UnifiedConfig,
    scope: WorkspaceScope,
    state: RebaseState,
    *,
    conflict_resolver: ConflictResolver | None = None,
    rebase_stop_resolver: RebaseStopResolver | None = None,
    display: ParallelDisplay | None = None,
    readiness: TreeReadinessAssessment | None = None,
    sleep: Callable[[float], None] | None = None,
    jitter: Callable[[], float] | None = None,
    force_retry: bool = False,
    recovery_controller: RecoveryController | None = None,
) -> RebaseState | None:
    from ralph.pipeline._integration_recovery_controller import (
        entry_recovery_controller,
        shared_recovery_controller,
    )

    controller = entry_recovery_controller(scope.root, config, recovery_controller)
    with (
        shared_recovery_controller(controller),
        watching_ignored_files(scope.root),
        holding_back_agent_files(scope.root),
    ):
        return _integrate_before_planning(
            config,
            scope,
            state,
            conflict_resolver=conflict_resolver,
            rebase_stop_resolver=rebase_stop_resolver,
            display=display,
            readiness=readiness,
            sleep=sleep,
            jitter=jitter,
            force_retry=force_retry,
            recovery_controller=controller,
        )


def _integrate_before_planning(
    config: UnifiedConfig,
    scope: WorkspaceScope,
    state: RebaseState,
    *,
    conflict_resolver: ConflictResolver | None,
    rebase_stop_resolver: RebaseStopResolver | None,
    display: ParallelDisplay | None,
    readiness: TreeReadinessAssessment | None,
    sleep: Callable[[float], None] | None,
    jitter: Callable[[], float] | None,
    force_retry: bool,
    recovery_controller: RecoveryController,
) -> RebaseState | None:
    root = scope.root
    retained = retained_integration_reason(root)
    if retained is not None:
        from ralph.pipeline._integration_continuation import config_for_owned_integration

        config = config_for_owned_integration(config)
        recovered = recover_incomplete_integration(
            scope,
            config=config,
            conflict_resolver=conflict_resolver,
            rebase_stop_resolver=rebase_stop_resolver,
            recovery_controller=recovery_controller,
            force_retry=True,
        )
        if recovery_retained_record(recovered) or (
            recovered is not None and recovered.fast_forwarded
        ):
            return recovered
    target = (
        resolve_integration_target(config, root) if config.general.auto_integrate_enabled else None
    )
    if target is None:
        return None
    unfinished = _settle_half_started_rebase(root, target) or _finish_paused_rebase(
        config,
        root,
        target,
        rebase_stop_resolver,
        force_retry=force_retry,
        recovery_controller=recovery_controller,
    )
    if unfinished is not None:
        return unfinished
    _reattach_head_if_detached(root, config=config, auto_integrate_target=target)
    folded = 0 if retained is not None else fold_agent_commits_before_integration(root, target)
    if folded:
        readiness = None
    if readiness is None:
        readiness = assess_tree_readiness(root)
    if (
        readiness.integration_ready
        or lands_without_worktree(root, target, readiness, just_folded=folded > 0)
    ) and not branch_relation(root, target).needs_catch_up:
        return auto_integrate_after_commit(
            config,
            scope,
            state,
            conflict_resolver=conflict_resolver,
            rebase_stop_resolver=rebase_stop_resolver,
            display=display,
            sleep=sleep,
            jitter=jitter,
            recovery_controller=recovery_controller,
        )
    staged_block = _record_staged_block(root, target, readiness=readiness)
    if staged_block is not None:
        return staged_block
    from ralph.pipeline.auto_integrate_recovery_terminal import post_attempt_verify

    post_attempt_verify(root, expected_head_sha=None, owns_resolution=False)
    return _integrate_with_force_merge(
        config,
        root,
        target,
        conflict_resolver,
        rebase_stop_resolver=rebase_stop_resolver,
        display=display,
    )


def _evaluate_paused_resolution(
    result: object,
    target: str,
) -> tuple[bool, RebaseState | None]:
    from ralph.pipeline.rebase_resolution_result import RebaseResolutionResult
    from ralph.pipeline.stop_resolution_blocked import StopResolutionBlocked

    if isinstance(result, StopResolutionBlocked):
        return True, record_conflict(reason=result.reason, target=target)
    outcome = result.outcome if isinstance(result, RebaseResolutionResult) else result
    failure_cause = (
        result.failure_cause
        if isinstance(result, RebaseResolutionResult)
        else ResolutionFailureCause.NONE
    )
    result_reason = result.reason if isinstance(result, RebaseResolutionResult) else None
    match outcome:
        case ResolvedOutcome():
            return True, None
        case WaitingOutcome() | RetryLaterOutcome() | ConfigFailureOutcome() | UnknownOutcome():
            return True, record_conflict(
                reason=(
                    result_reason
                    or "rebase already in progress could not be resolved; the resolver is asked again"
                ),
                target=target,
                failure_cause=failure_cause,
            )
        case NextStrategyOutcome():
            return False, None
        case _:
            return False, None


def _abort_and_fallback_merge(
    config: UnifiedConfig,
    root: Path,
    target: str,
    resolver: RebaseStopResolver | None,
) -> RebaseState | None:
    from ralph.git.merge import observe_branch_sha
    from ralph.git.rebase.rebase import abort_rebase
    from ralph.pipeline.auto_integrate_record import clear_record

    saved_feature_tip: str | None = None
    with suppress(OSError, RuntimeError, ValueError):
        tip, ok = observe_branch_sha(root, "feature")
        if ok and tip:
            saved_feature_tip = tip

    try:
        abort_rebase(repo_root=root)
        clear_record(root)
        if saved_feature_tip is not None:
            from ralph.git.subprocess_runner import run_git

            run_git(
                ("update-ref", "refs/heads/feature", saved_feature_tip),
                cwd=root,
                label="auto-integrate:update-feature-ref",
            )
        outcome, _retry = _integrate_once(
            config,
            root,
            target,
            conflict_resolver=None,
            require_in_sync=True,
            rebase_stop_resolver=resolver,
            prefer_merge=PAUSED_REBASE_RECOVERY_PREFERS_MERGE,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("abort_rebase or merge fallback failed: {}", exc)
        return None
    else:
        return outcome


def _settle_half_started_rebase(root: Path, target: str) -> RebaseState | None:
    from ralph.pipeline._half_started_rebase_recovery import settle_half_started_rebase
    from ralph.pipeline.auto_integrate_record import read_record

    blocked = settle_half_started_rebase(root, read_record(root))
    if not blocked:
        return None
    logger.warning("{}: {}", root, blocked)
    return record_conflict(reason=blocked, target=target)


def _finish_paused_rebase(
    config: UnifiedConfig,
    root: Path,
    target: str,
    resolver: RebaseStopResolver | None,
    *,
    force_retry: bool = False,
    recovery_controller: RecoveryController,
) -> RebaseState | None:
    try:
        if not rebase_in_progress(root):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    from ralph.git.merge import observe_branch_sha
    from ralph.pipeline.conflict_resolution.rebase_loop import (
        current_rebase_identity,
        finish_resolved_rebase_stops,
    )

    with suppress(OSError, RuntimeError, ValueError):
        feature_sha, _ = current_rebase_identity(root)
        tip, ok = observe_branch_sha(root, "feature")
        if ok and feature_sha and tip and feature_sha != tip:
            return _abort_and_fallback_merge(config, root, target, resolver)

    if finish_resolved_rebase_stops(root, target) or resolver is None:
        return None
    from ralph.pipeline._stop_resolution_entry import (
        attempt_stop_resolution,
        resolution_gate_record,
    )
    from ralph.pipeline.auto_integrate_record import read_record
    from ralph.pipeline.stop_resolution_trigger import StopResolutionTrigger

    result = attempt_stop_resolution(
        None,
        StopResolutionTrigger(
            name="rebase_stop",
            root=root,
            target=target,
            resolver=resolver,
            record=read_record(root) or resolution_gate_record(root, target),
            config=config,
            conflict_config=config.conflict_resolution,
            recovery_controller=recovery_controller,
            force_retry=force_retry,
        ),
    )
    handled, state = _evaluate_paused_resolution(result, target)
    if handled:
        return state
    return _abort_and_fallback_merge(config, root, target, resolver)


def _record_staged_block(
    root: Path,
    target: str,
    *,
    readiness: TreeReadinessAssessment | None = None,
) -> RebaseState | None:
    if readiness is None:
        readiness = assess_tree_readiness(root)
    if readiness.integration_ready:
        return None
    reason = (
        readiness.blocking_reasons[0]
        if readiness.blocking_reasons
        else "worktree not clean; uncommitted tracked changes deferred catch-up integration"
    )
    if reason == DIRTY_TREE_REASON:
        log_rebase_wait(root, target)
    kind = identify_planning_obstruction(reason)
    recorded = record_skip(reason=reason, target=target)
    return recorded.model_copy(update={"last_planning_obstruction": kind.value})


def _integrate_with_force_merge(
    config: UnifiedConfig,
    root: Path,
    target: str,
    conflict_resolver: ConflictResolver | None,
    *,
    rebase_stop_resolver: RebaseStopResolver | None,
    display: ParallelDisplay | None,
) -> RebaseState | None:
    outcome, _retry = _integrate_once(
        config,
        root,
        target,
        conflict_resolver,
        require_in_sync=True,
        rebase_stop_resolver=rebase_stop_resolver,
        display=display,
    )
    return outcome
