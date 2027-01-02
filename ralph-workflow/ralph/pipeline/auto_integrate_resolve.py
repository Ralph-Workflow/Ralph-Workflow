from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import assert_never

from loguru import logger

from ralph.git.merge import (
    MERGE_STATE_IN_PROGRESS,
    MERGE_STATE_NONE,
    MergeResult,
    abort_merge,
    merge_state,
    merge_target_into_current,
    paths_with_conflict_markers,
    stage_paths,
    staged_conflict_marker_paths,
    unmerged_paths,
)
from ralph.git.resolution_failure_cause import ResolutionFailureCause
from ralph.pipeline._pending_merge_commit import (
    mark_pending_merge,
    prepare_pending_merge,
    resume_pending_merge,
)
from ralph.pipeline._retained_resolution_scope import retained_merge_paths
from ralph.pipeline.auto_integrate_record import read_record
from ralph.pipeline.conflict_resolution.interrupted_round import (
    forget_round,
    remember_round,
    settle_interrupted_round,
)
from ralph.pipeline.conflict_resolution.state_before_agent import (
    StateBeforeAgent,
    only_the_resolution_is_left,
    put_back_unrequested,
    record_state_before_agent,
)
from ralph.pipeline.mechanical_finish import merged_commit_paths, unstaged_resolution_edits
from ralph.pipeline.resolution_outcome import (
    ConfigFailureOutcome,
    NextStrategyOutcome,
    ResolvedOutcome,
    RetryLaterOutcome,
    StopResolutionOutcome,
    UnknownOutcome,
    WaitingOutcome,
)
from ralph.pipeline.resolution_outcome_producer import (
    classify_resolution_failure,
    stop_resolution_outcome_from_legacy,
)
from ralph.program_name import check_config_hint

_UNMERGED_QUERY_FAILED = "<unmerged-path-query-failed>"

ConflictResolver = Callable[[Path, str], StopResolutionOutcome]


RESOLUTION_FAILED = "resolution_failed"
MERGE_COMMIT_PENDING = "merge_commit_pending"
_RETAINED_RESOLUTION_REASON = "conflict resolution incomplete; progress retained"


def endpoint_merge_with_resolution(
    root: Path,
    target: str,
    resolver: ConflictResolver | None,
) -> MergeResult | None:
    keep = resolver is not None
    try:
        result = merge_target_into_current(root, target, keep_conflicts=keep)
    except (OSError, RuntimeError, ValueError, KeyError) as merge_exc:
        logger.warning("auto_integrate: endpoint merge raised: {}", merge_exc)
        return _retain_uncertain_merge(root, target, f"merge command failed: {merge_exc}")
    if result.outcome != "conflict" or resolver is None:
        return result
    state = merge_state(root)
    if state != MERGE_STATE_IN_PROGRESS:
        if state != MERGE_STATE_NONE:
            return _retain_uncertain_merge(
                root, target, "merge state unreadable; progress retained"
            )
        return result
    resolved = resolve_and_commit_with_reason(root, target, resolver)
    if resolved.outcome not in {"success", MERGE_COMMIT_PENDING}:
        _abort_merge_safely(root)
    return resolved


def _retain_uncertain_merge(root: Path, target: str, reason: str) -> MergeResult:
    try:
        mark_pending_merge(root, target, resolving=True)
    except (OSError, RuntimeError, ValueError) as exc:
        reason = f"{reason}; ownership persistence failed: {exc}"
    return MergeResult(
        MERGE_COMMIT_PENDING, reason, failure_cause=ResolutionFailureCause.CONTEXT_FAILURE
    )


def resolve_and_commit_with_reason(
    root: Path,
    target: str,
    resolver: ConflictResolver,
) -> MergeResult:
    if unsettled := settle_interrupted_round(root):
        logger.warning("conflict_resolution: {}", unsettled)
        return _not_only_the_resolution(unsettled)
    unmerged = unmerged_paths(root)
    staged_markers = staged_conflict_marker_paths(root)
    conflicted = [*unmerged, *staged_markers]
    retained = read_record(root)
    if retained is not None and retained.resolving_merge:
        conflicted = list(retained_merge_paths(root, tuple(conflicted))) or list(
            unstaged_resolution_edits(root, merged_commit_paths(root))
        )
    elif not conflicted:
        return _stage_verify_and_commit(root, [], target)
    refusal = _merge_scope_refusal(root, target, conflicted)
    if refusal is not None:
        return refusal
    result = _launch_stop_resolution(root, target, resolver, tuple(conflicted))
    if result.outcome != "success":
        return result
    return _commit_resolved_merge(root, conflicted, target)


def _launch_stop_resolution(
    root: Path,
    target: str,
    resolver: ConflictResolver,
    conflicted: tuple[str, ...],
) -> MergeResult:
    try:
        from ralph.pipeline._stop_resolution_entry import (
            attempt_stop_resolution,
            resolution_gate_record,
        )
        from ralph.pipeline.effect_executor import current_agent_effect_dependencies
        from ralph.pipeline.stop_resolution_blocked import StopResolutionBlocked
        from ralph.pipeline.stop_resolution_trigger import StopResolutionTrigger

        recovery_controller = current_agent_effect_dependencies().recovery_controller
        raw_resolution = attempt_stop_resolution(
            None,
            StopResolutionTrigger(
                name="merge_stop",
                root=root,
                target=target,
                resolver=resolver,
                record=resolution_gate_record(root, target),
                recovery_controller=recovery_controller,
                eligible_agents=() if recovery_controller is None else None,
                launcher=lambda: _merge_resolution_result(
                    root,
                    target,
                    resolver,
                    tuple(conflicted),
                ),
            ),
        )
    except (OSError, RuntimeError, ValueError, KeyError) as resolver_exc:
        logger.warning("auto_integrate: conflict resolver raised: {}", resolver_exc)
        return _resolver_exception_result(resolver_exc, tuple(conflicted))

    if isinstance(raw_resolution, StopResolutionBlocked):
        return MergeResult(
            MERGE_COMMIT_PENDING,
            raw_resolution.reason,
            failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
        )
    if isinstance(raw_resolution, MergeResult):
        return raw_resolution
    raise TypeError("merge stop resolution returned an invalid result")


def _merge_scope_refusal(
    root: Path,
    target: str,
    conflicted: list[str],
) -> MergeResult | None:
    if _UNMERGED_QUERY_FAILED in conflicted or "<staged-marker-query-failed>" in conflicted:
        logger.warning(
            "auto_integrate: no readable conflicted paths to resolve: {}",
            conflicted,
        )
        return MergeResult(
            MERGE_COMMIT_PENDING,
            "no readable conflicted paths; resolution retained",
            failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
        )
    try:
        mark_pending_merge(root, target, resolving=True)
    except (OSError, RuntimeError, ValueError) as exc:
        return MergeResult(
            MERGE_COMMIT_PENDING,
            f"cannot protect merge resolution: {exc}",
            failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
        )
    return None


def _commit_resolved_merge(root: Path, conflicted: list[str], target: str) -> MergeResult:
    if not conflicted:
        return MergeResult(
            MERGE_COMMIT_PENDING,
            "original resolution scope unavailable; progress retained",
            failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
        )
    return _stage_verify_and_commit(root, conflicted, target)


def _merge_resolution_result(
    root: Path,
    target: str,
    resolver: ConflictResolver,
    conflicted: tuple[str, ...],
) -> MergeResult:
    before = record_state_before_agent(root)
    if before is None:
        return _not_only_the_resolution("the state before the resolution could not be recorded")
    record = read_record(root)
    scope = {*conflicted, *(() if record is None else record.resolving_paths)}
    only_the_resolution = False
    remember_round(root, before, scope)
    try:
        outcome = resolver(root, target)
    finally:
        only_the_resolution = _put_the_rest_back(root, before, scope)
        if only_the_resolution:
            forget_round(root)
    result = handle_unsuccessful_resolution(outcome, None, conflicted=conflicted)
    if result.outcome == "success" and not only_the_resolution:
        return _not_only_the_resolution(
            "changes outside the conflict could not be put back; the log names the paths"
        )
    return result


def _put_the_rest_back(root: Path, before: StateBeforeAgent, scope: set[str]) -> bool:
    if merge_state(root) != MERGE_STATE_IN_PROGRESS:
        logger.warning(
            "conflict_resolution: the resolver ended the merge itself; its changes outside the "
            "conflict were not checked"
        )
        return True
    return only_the_resolution_is_left(put_back_unrequested(root, before, scope), "the merge")


def _not_only_the_resolution(reason: str) -> MergeResult:
    return MergeResult(
        MERGE_COMMIT_PENDING, reason, failure_cause=ResolutionFailureCause.CONTEXT_FAILURE
    )


def _handle_sealed_outcome(
    result: StopResolutionOutcome,
    reason: str | None,
) -> MergeResult:
    match result:
        case ResolvedOutcome():
            return MergeResult("success", failure_cause=ResolutionFailureCause.NONE)
        case WaitingOutcome(external_condition=condition, resumes_when=resumes_when):
            return MergeResult(
                outcome=MERGE_COMMIT_PENDING,
                reason=f"waiting for {condition}; resumes when {resumes_when}",
                failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
            )
        case RetryLaterOutcome(until=until, on_change=on_change):
            eff_cause = result.failure_cause
            if eff_cause is None:
                if on_change and "conflict" in on_change:
                    eff_cause = ResolutionFailureCause.UNRESOLVED_CONFLICT
                else:
                    eff_cause = ResolutionFailureCause.AGENT_FAILURE
            return MergeResult(
                outcome=MERGE_COMMIT_PENDING,
                reason=reason
                or on_change
                or (f"retry after {until}" if until is not None else _RETAINED_RESOLUTION_REASON),
                failure_cause=eff_cause,
            )
        case NextStrategyOutcome(strategy=strategy):
            return MergeResult(
                outcome=MERGE_COMMIT_PENDING,
                reason=f"continuing with autonomous strategy: {strategy}",
                failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
            )
        case ConfigFailureOutcome(file=file):
            return MergeResult(
                outcome=MERGE_COMMIT_PENDING,
                reason=check_config_hint(file),
                failure_cause=ResolutionFailureCause.CONFIG_FAILURE,
            )
        case UnknownOutcome(error=error):
            return MergeResult(
                outcome=MERGE_COMMIT_PENDING,
                reason=f"unclassified resolution failure; advancing strategy: {error}",
                failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
            )
        case _ as unreachable:
            assert_never(unreachable)


def _resolver_exception_result(
    resolver_exc: BaseException,
    conflicted: tuple[str, ...],
) -> MergeResult:
    reason = f"resolver raised: {resolver_exc}; partial resolution retained"
    outcome = classify_resolution_failure(
        terminal_reason=None,
        failure_cause=ResolutionFailureCause.AGENT_FAILURE,
        reason=reason,
        paths=conflicted,
        config_error=resolver_exc,
    )
    return _handle_sealed_outcome(stop_resolution_outcome_from_legacy(outcome), reason)


def handle_unsuccessful_resolution(
    result: object,
    reason: str | None,
    conflicted: tuple[str, ...] = (),
) -> MergeResult:
    if isinstance(
        result,
        (
            ResolvedOutcome,
            WaitingOutcome,
            RetryLaterOutcome,
            NextStrategyOutcome,
            ConfigFailureOutcome,
            UnknownOutcome,
        ),
    ):
        return _handle_sealed_outcome(result, reason)
    if result is True:
        return MergeResult("success", failure_cause=ResolutionFailureCause.NONE)
    return _handle_sealed_outcome(
        RetryLaterOutcome(
            on_change=reason or _RETAINED_RESOLUTION_REASON,
            unresolved_paths=conflicted,
        ),
        reason,
    )


_handle_unsuccessful_resolution = handle_unsuccessful_resolution


def _clear_ort_residue(root: Path, conflicted: tuple[str, ...]) -> None:
    from ralph.pipeline.conflict_resolution.rebase_loop import _remove_ort_residue

    try:
        _remove_ort_residue(root, conflicted)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("auto_integrate: could not clear ort residue: {}", exc)


def _stage_verify_and_commit(root: Path, conflicted: list[str], target: str) -> MergeResult:
    try:
        return _stage_and_verify(root, conflicted, target)
    except (OSError, RuntimeError, ValueError) as exc:
        return MergeResult(
            MERGE_COMMIT_PENDING,
            f"resolution staging failed: {exc}; progress retained",
            failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
        )


def _stage_and_verify(root: Path, conflicted: list[str], target: str) -> MergeResult:
    _clear_ort_residue(root, tuple(conflicted))
    if not stage_paths(root, conflicted):
        logger.warning("auto_integrate: failed to stage resolved paths: {}", conflicted)
        return MergeResult(
            MERGE_COMMIT_PENDING,
            "the resolution did not prove out against the worktree; progress retained",
            failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
        )
    marked = [
        *paths_with_conflict_markers(root, conflicted),
        *staged_conflict_marker_paths(root),
    ]
    if marked:
        logger.warning(
            "auto_integrate: conflict markers remain after resolution: {}",
            marked,
        )
        return MergeResult(
            MERGE_COMMIT_PENDING,
            "the resolution did not prove out against the worktree; progress retained",
            failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
        )
    remaining = unmerged_paths(root)
    if remaining:
        logger.warning("auto_integrate: conflicts remain after resolution: {}", remaining)
        return MergeResult(
            MERGE_COMMIT_PENDING,
            "the resolution did not prove out against the worktree; progress retained",
            failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
        )
    return _commit_verified_merge(root, target)


def _commit_verified_merge(root: Path, target: str) -> MergeResult:
    try:
        prepared_error = prepare_pending_merge(root, target)
        if prepared_error is not None:
            return MergeResult(
                MERGE_COMMIT_PENDING,
                prepared_error,
                failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
            )
        record = read_record(root)
        if record is None:
            return MergeResult(
                MERGE_COMMIT_PENDING,
                "prepared merge record unreadable",
                failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
            )
        resumed = resume_pending_merge(root, record)
        if isinstance(resumed, str):
            return MergeResult(
                MERGE_COMMIT_PENDING,
                resumed,
                failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
            )
    except (OSError, RuntimeError, ValueError) as exc:
        return MergeResult(
            MERGE_COMMIT_PENDING,
            f"verified merge commit pending: {exc}",
            failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
        )
    return MergeResult("success", failure_cause=ResolutionFailureCause.NONE)


def _abort_merge_safely(root: Path) -> None:
    try:
        if abort_merge(root):
            return
        state = merge_state(root)
        if state != MERGE_STATE_NONE:
            logger.warning(
                "auto_integrate: merge not proven aborted in {} (state {}); "
                "later integrations will be blocked until it is resolved",
                root,
                state,
            )
    except (OSError, RuntimeError, ValueError) as abort_exc:
        logger.warning("auto_integrate: abort_merge failed: {}", abort_exc)
