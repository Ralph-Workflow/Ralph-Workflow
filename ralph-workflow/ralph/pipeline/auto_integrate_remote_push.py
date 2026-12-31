from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from ralph.git import remote_push as _remote_push_module
from ralph.git.merge import branch_sha
from ralph.git.rebase.rebase import rebase_in_progress
from ralph.pipeline._integration_action import RebaseOutcomeKind
from ralph.pipeline._publication_state_machine import (
    PublicationDecision,
    next_publication_action,
)
from ralph.pipeline.auto_integrate_sync import (
    REFRESH_DIVERGED,
    REFRESH_NO_REMOTE,
    REFRESH_ORIGIN_AHEAD,
    REFRESH_UNREACHABLE,
)
from ralph.pipeline.integration_actions import current_clock
from ralph.pipeline.rebase_state import RebaseState
from ralph.pipeline.resolution_outcome import (
    ConfigFailureOutcome,
    NextStrategyOutcome,
    ResolvedOutcome,
    RetryLaterOutcome,
    UnknownOutcome,
    WaitingOutcome,
    assert_never,
)
from ralph.program_name import check_config_hint

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.config.models import UnifiedConfig
    from ralph.pipeline.auto_integrate_ff import RemoteClient
    from ralph.pipeline.auto_integrate_remote_client import (
        _DefaultRemoteClient,
    )
    from ralph.pipeline.conflict_resolution import RebaseStopResolver


def _default_remote_client() -> _DefaultRemoteClient:
    from ralph.pipeline.auto_integrate_remote_client import _DEFAULT_REMOTE_CLIENT

    return _DEFAULT_REMOTE_CLIENT


__all__ = [
    "PUSH_RETRY_DELAYS_SECONDS",
    "_PushOutcome",
    "_align_target_with_remote",
    "_attempt_reconcile_and_push",
    "_probe_refresh_outcome",
    "_reconcile_in_progress_rebase",
    "_remote_push_module",
    "push_single_remote",
    "push_target_after_landing",
    "reconcile_after_rejected_push",
]


_MAX_REMOTE_SYNC_ATTEMPTS = 3
PUSH_RETRY_DELAYS_SECONDS: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0)
_TRANSIENT_PUSH_STATUSES = frozenset(
    {_remote_push_module.PushStatus.UNREACHABLE, _remote_push_module.PushStatus.TIMEOUT}
)


def _say_main_moved(target: str, remote: str) -> None:
    logger.info("{} moved on {} while pushing; trying again", target, remote)


def _why_unpublished(target: str, detail: str, *, lost_race: bool) -> str:
    return f"{target} kept moving: another run was faster" if lost_race else detail


def _safe_target_sha(repo_root: Path, target: str) -> str | None:
    try:
        return branch_sha(repo_root, target)
    except (OSError, RuntimeError, ValueError, KeyError):
        return None


def _observe_remote_tracking_sha(
    repo_root: Path,
    target: str,
    *,
    remote: str,
    remote_client: RemoteClient | None = None,
) -> str | None:
    client = remote_client or _default_remote_client()
    try:
        return client.observe_remote_sha(repo_root, target, remote=remote)
    except (OSError, RuntimeError, ValueError, KeyError):
        return None


def push_single_remote(
    repo_root: Path,
    target: str,
    *,
    remote: str,
    record: RebaseState,
    timeout_seconds: float = _remote_push_module.PUSH_TIMEOUT_SECONDS,
    remote_client: RemoteClient | None = None,
) -> tuple[_remote_push_module.PushResult | None, PublicationDecision]:
    decision = next_publication_action(
        record,
        record=None,
        remote_unavailable=False,
        configured_remote=remote,
    )
    if decision is not PublicationDecision.PUBLISH_NOW:
        return None, decision

    client = remote_client or _default_remote_client()
    try:
        result = client.push_branch(
            repo_root,
            target,
            remote=remote,
            timeout_seconds=timeout_seconds,
        )
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning(
            "auto_integrate: push_branch raised unexpectedly for {}/{}: {}",
            remote,
            target,
            exc,
        )
        status = (
            _remote_push_module.PushStatus.TIMEOUT
            if isinstance(exc, TimeoutError)
            or "timeout" in str(exc).lower()
            or "timed out" in str(exc).lower()
            else _remote_push_module.PushStatus.UNREACHABLE
        )
        result = _remote_push_module.PushResult(
            status,
            remote,
            target,
            detail=str(exc) or status.value,
        )
    typed_result = _coerce_push_result(result, remote=remote, target=target)
    is_unavailable = typed_result.status in {
        _remote_push_module.PushStatus.UNREACHABLE,
        _remote_push_module.PushStatus.TIMEOUT,
    }
    post_decision = next_publication_action(
        record,
        record=None,
        remote_unavailable=is_unavailable,
        configured_remote=remote,
    )
    return typed_result, post_decision


def push_target_after_landing(
    config: UnifiedConfig | None,
    repo_root: Path,
    target: str,
    record: RebaseState,
    *,
    remote: str | None = None,
    remote_client: RemoteClient | None = None,
) -> RebaseState:
    from ralph.pipeline.auto_integrate_remote_sync import (
        remote_sync_enabled,
        remote_target_name,
    )

    if not remote_sync_enabled(config):
        decision = next_publication_action(
            record,
            record=None,
            remote_unavailable=False,
            configured_remote=None,
        )
        return record.set_publication_decision(decision)
    chosen_remote = remote if isinstance(remote, str) and remote else remote_target_name(config)

    import ralph.pipeline.auto_integrate_remote_sync as _remote_sync

    local_sha = _safe_target_sha(repo_root, target)
    observed_remote_sha = _observe_remote_tracking_sha(
        repo_root, target, remote=chosen_remote, remote_client=remote_client
    )
    if (
        local_sha is not None
        and observed_remote_sha is not None
        and local_sha == observed_remote_sha
    ):
        return _remote_sync._record_publication_failure(
            record,
            last_remote_sync=_remote_sync.REMOTE_ALREADY_CURRENT,
            last_reason="local and remote already converge; push skipped",
            fast_forwarded=True,
            publication_decision=PublicationDecision.PUBLICATION_TERMINAL,
        )

    push_fn = _remote_sync.push_single_remote
    push_record = (
        record.model_copy(update={"freshness_verdict": "verified"})
        if record.fast_forwarded
        else record
    )
    typed_result, decision = push_fn(
        repo_root,
        target,
        remote=chosen_remote,
        record=push_record,
        remote_client=remote_client,
    )
    said_main_moved = False
    for retry, delay in enumerate(PUSH_RETRY_DELAYS_SECONDS, start=1):
        if typed_result is None or typed_result.status not in _TRANSIENT_PUSH_STATUSES:
            break
        if not typed_result.lost_race:
            logger.warning(
                "auto_integrate: push of '{}' to '{}' failed ({}); retry {} of {} in {:.0f}s",
                target,
                chosen_remote,
                typed_result.detail or typed_result.status.value,
                retry,
                len(PUSH_RETRY_DELAYS_SECONDS),
                delay,
            )
        elif not said_main_moved:
            _say_main_moved(target, chosen_remote)
            said_main_moved = True
        current_clock().sleep(delay)
        typed_result, decision = push_fn(
            repo_root,
            target,
            remote=chosen_remote,
            record=push_record,
            remote_client=remote_client,
        )
    if typed_result is not None and typed_result.status in _TRANSIENT_PUSH_STATUSES:
        logger.warning(
            "auto_integrate: '{}' is still unpublished on '{}' after {} push retries ({}); "
            "every following seam pushes again until it lands",
            target,
            chosen_remote,
            len(PUSH_RETRY_DELAYS_SECONDS),
            _why_unpublished(
                target,
                typed_result.detail or typed_result.status.value,
                lost_race=typed_result.lost_race,
            ),
        )
    if typed_result is None:
        return record.set_publication_decision(decision)
    if not typed_result.success and typed_result.status not in _TRANSIENT_PUSH_STATUSES:
        if not typed_result.lost_race:
            logger.warning("auto_integrate: {}", typed_result.summary)
        elif not said_main_moved:
            _say_main_moved(target, chosen_remote)
    post_decision = _post_push_publication_decision(typed_result)
    outcome = (
        RebaseOutcomeKind.REMOTE_PUSHED if typed_result.success else RebaseOutcomeKind.REMOTE_FAILED
    )
    return record.set_publication_decision(post_decision).model_copy(
        update={
            "last_push": typed_result.summary,
            "last_remote": typed_result.remote,
            "last_push_status": typed_result.status.value,
            "last_pushed_sha": local_sha if typed_result.success else record.last_pushed_sha,
            "last_remote_sync": _remote_sync_status(typed_result.status),
            "last_outcome": outcome,
            "last_reason": (
                None if typed_result.success else typed_result.detail or typed_result.status.value
            ),
        },
    )


def _post_push_publication_decision(
    typed_result: _remote_push_module.PushResult,
) -> PublicationDecision:
    terminal_statuses = {
        _remote_push_module.PushStatus.PUSHED,
        _remote_push_module.PushStatus.CREATED,
    }
    if typed_result.status in terminal_statuses:
        return PublicationDecision.PUBLICATION_TERMINAL
    if typed_result.status in {
        _remote_push_module.PushStatus.UNREACHABLE,
        _remote_push_module.PushStatus.TIMEOUT,
    }:
        return PublicationDecision.PUBLISH_DEFERRED_REMOTE
    if typed_result.status == _remote_push_module.PushStatus.NON_FAST_FORWARD:
        return PublicationDecision.PUBLISH_DEFERRED_FRESHNESS
    return PublicationDecision.PUBLICATION_BLOCKED


def _coerce_push_result(
    result: _remote_push_module.PushResult | str, *, remote: str, target: str
) -> _remote_push_module.PushResult:
    if isinstance(result, _remote_push_module.PushResult):
        return result
    if result == f"pushed {target} to {remote}":
        return _remote_push_module.PushResult(_remote_push_module.PushStatus.PUSHED, remote, target)
    if result == f"remote '{remote}' not configured":
        return _remote_push_module.PushResult(
            _remote_push_module.PushStatus.MISSING_REMOTE, remote, target
        )
    return _remote_push_module.PushResult(
        _remote_push_module.PushStatus.NON_FAST_FORWARD, remote, target, result
    )


def _remote_sync_status(status: _remote_push_module.PushStatus) -> str:
    from ralph.pipeline.auto_integrate_remote_sync import (
        REMOTE_AUTH_FAILED,
        REMOTE_CREATED,
        REMOTE_NO_REMOTE,
        REMOTE_PUSH_REJECTED,
        REMOTE_PUSHED,
        REMOTE_REJECTED_BY_HOOK,
        REMOTE_REMOTE_UNREACHABLE,
        REMOTE_TIMEOUT,
    )

    outcomes = {
        _remote_push_module.PushStatus.PUSHED: REMOTE_PUSHED,
        _remote_push_module.PushStatus.CREATED: REMOTE_CREATED,
        _remote_push_module.PushStatus.MISSING_REMOTE: REMOTE_NO_REMOTE,
        _remote_push_module.PushStatus.NON_FAST_FORWARD: REMOTE_PUSH_REJECTED,
        _remote_push_module.PushStatus.TIMEOUT: REMOTE_TIMEOUT,
        _remote_push_module.PushStatus.AUTH_FAILED: REMOTE_AUTH_FAILED,
        _remote_push_module.PushStatus.HOOK_REJECTED: REMOTE_REJECTED_BY_HOOK,
        _remote_push_module.PushStatus.UNREACHABLE: REMOTE_REMOTE_UNREACHABLE,
    }
    return outcomes[status]


@dataclass
class _PushOutcome:
    success: bool
    summary: str
    pushed: bool
    status: _remote_push_module.PushStatus | None = None
    created_remote_branch: bool = False
    lost_race: bool = False


def reconcile_after_rejected_push(
    config: UnifiedConfig | None,
    repo_root: Path,
    target: str,
    record: RebaseState,
    *,
    remote: str | None = None,
    max_attempts: int = _MAX_REMOTE_SYNC_ATTEMPTS,
    reintegrate: Callable[[], bool] | None = None,
    rebase_stop_resolver: RebaseStopResolver | None = None,
    remote_client: RemoteClient | None = None,
) -> RebaseState:
    from ralph.pipeline.auto_integrate_remote_sync import (
        REMOTE_PULL_FAILED,
        remote_sync_enabled,
        remote_target_name,
    )

    if not remote_sync_enabled(config):
        return record
    chosen_remote = remote if isinstance(remote, str) and remote else remote_target_name(config)

    final_record = record
    causes: list[str] = []
    attempts = 0
    for attempts in range(1, max_attempts + 1):
        outcome = _attempt_reconcile_and_push(
            repo_root=repo_root,
            target=target,
            remote=chosen_remote,
            config=config,
            reintegrate=reintegrate,
            rebase_stop_resolver=rebase_stop_resolver,
            record=final_record,
            remote_client=remote_client,
        )
        decision = next_publication_action(
            final_record,
            record=None,
            remote_unavailable=outcome.status == _remote_push_module.PushStatus.UNREACHABLE,
            configured_remote=chosen_remote,
        )
        post_decision = (
            _post_push_publication_decision(
                _remote_push_module.PushResult(
                    outcome.status,
                    chosen_remote,
                    target,
                    detail=outcome.summary,
                )
            )
            if outcome.status is not None
            else decision
        )
        final_record = final_record.model_copy(
            update={
                "last_push": outcome.summary,
                "last_remote": chosen_remote,
                "last_push_status": outcome.status.value if outcome.status is not None else None,
                "last_pushed_sha": (
                    _safe_target_sha(repo_root, target)
                    if outcome.success
                    else final_record.last_pushed_sha
                ),
                "last_remote_sync": (
                    _remote_sync_status(outcome.status)
                    if outcome.status is not None
                    else REMOTE_PULL_FAILED
                ),
                "last_outcome": (
                    RebaseOutcomeKind.REMOTE_PUSHED
                    if outcome.success
                    else RebaseOutcomeKind.REMOTE_FAILED
                ),
            },
        ).set_publication_decision(post_decision)
        if outcome.success:
            return final_record
        cause = _why_unpublished(target, outcome.summary, lost_race=outcome.lost_race)
        if outcome.lost_race and attempts < max_attempts and cause not in causes:
            _say_main_moved(target, chosen_remote)
        if cause not in causes:
            causes.append(cause)
        if not outcome.pushed:
            break
    if causes:
        logger.warning(
            "auto_integrate: '{}' is still unpublished on '{}' after {} attempt(s) ({}); "
            "every following seam pushes again until it lands",
            target,
            chosen_remote,
            attempts,
            "; ".join(causes),
        )
    return final_record


def _probe_refresh_outcome(refresh: str, remote: str, target: str) -> _PushOutcome | None:
    if refresh == REFRESH_NO_REMOTE:
        return _PushOutcome(
            success=False,
            summary=f"remote '{remote}' not configured",
            pushed=False,
            status=_remote_push_module.PushStatus.MISSING_REMOTE,
        )
    if refresh == REFRESH_UNREACHABLE:
        from ralph.pipeline.auto_integrate_remote_sync import REMOTE_REMOTE_UNREACHABLE

        return _PushOutcome(
            success=False,
            summary=f"push of {target} to {remote} failed: {REMOTE_REMOTE_UNREACHABLE}",
            pushed=True,
            status=_remote_push_module.PushStatus.UNREACHABLE,
        )
    return None


def _reconcile_in_progress_rebase(
    repo_root: Path,
    target: str,
    config: UnifiedConfig | None,
    rebase_stop_resolver: RebaseStopResolver | None,
) -> _PushOutcome | None:
    if rebase_stop_resolver is not None:
        from ralph.pipeline._stop_resolution_entry import (
            attempt_stop_resolution,
            resolution_gate_record,
        )
        from ralph.pipeline.auto_integrate_record import read_record
        from ralph.pipeline.effect_executor import current_agent_effect_dependencies
        from ralph.pipeline.rebase_resolution_result import RebaseResolutionResult
        from ralph.pipeline.stop_resolution_blocked import StopResolutionBlocked
        from ralph.pipeline.stop_resolution_trigger import StopResolutionTrigger

        controller = current_agent_effect_dependencies().recovery_controller
        result = attempt_stop_resolution(
            None,
            StopResolutionTrigger(
                name="rebase_stop",
                root=repo_root,
                target=target,
                resolver=rebase_stop_resolver,
                record=read_record(repo_root) or resolution_gate_record(repo_root, target),
                conflict_config=None if config is None else config.conflict_resolution,
                recovery_controller=controller,
                eligible_agents=() if controller is None else None,
            ),
        )
        if isinstance(result, StopResolutionBlocked):
            return _PushOutcome(
                success=False,
                summary=result.reason,
                pushed=False,
            )
        if isinstance(result, RebaseResolutionResult):
            result = result.outcome
        if not isinstance(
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
            return _PushOutcome(
                success=False,
                summary=f"rebase in progress on {target} could not be resolved",
                pushed=False,
            )
        match result:
            case ResolvedOutcome():
                return None
            case (
                WaitingOutcome()
                | RetryLaterOutcome()
                | NextStrategyOutcome()
                | ConfigFailureOutcome()
                | UnknownOutcome()
            ):
                return _PushOutcome(
                    success=False,
                    summary=_resolution_reason(result, target),
                    pushed=False,
                )
            case _ as unreachable:
                assert_never(unreachable)
    from ralph.pipeline.conflict_resolution.abort import (
        abort_rebase_discarding_progress,
    )

    abort_rebase_discarding_progress(repo_root)
    return _PushOutcome(
        success=False,
        summary=f"rebase in progress on {target} cleanly aborted without resolver",
        pushed=False,
        status=_remote_push_module.PushStatus.NON_FAST_FORWARD,
    )


def _resolution_reason(
    outcome: ResolvedOutcome
    | WaitingOutcome
    | RetryLaterOutcome
    | NextStrategyOutcome
    | ConfigFailureOutcome
    | UnknownOutcome,
    target: str,
) -> str:
    match outcome:
        case ResolvedOutcome():
            return f"rebase in progress on {target} was resolved"
        case WaitingOutcome(external_condition=condition, resumes_when=resumes_when):
            return f"{condition}; resumes when {resumes_when}"
        case RetryLaterOutcome(until=until, on_change=on_change):
            return on_change or f"retry after {until}"
        case NextStrategyOutcome(strategy=strategy):
            return f"continue with autonomous strategy: {strategy}"
        case ConfigFailureOutcome(file=file):
            return check_config_hint(file)
        case UnknownOutcome(error=error):
            return str(error)
        case _ as unreachable:
            assert_never(unreachable)


def _align_target_with_remote(
    repo_root: Path,
    target: str,
    remote: str,
    refresh: str,
    config: UnifiedConfig | None,
    rebase_stop_resolver: RebaseStopResolver | None,
    remote_client: RemoteClient | None = None,
) -> _PushOutcome | None:
    rebase_ongoing = False
    try:
        rebase_ongoing = rebase_in_progress(repo_root)
    except (OSError, RuntimeError, ValueError, KeyError):
        rebase_ongoing = False

    if rebase_ongoing:
        ongoing_outcome = _reconcile_in_progress_rebase(
            repo_root, target, config, rebase_stop_resolver
        )
        if ongoing_outcome is not None:
            return ongoing_outcome
    elif refresh == REFRESH_DIVERGED:
        from ralph.pipeline.auto_integrate_remote_reconcile import reconcile_target_onto_remote
        from ralph.pipeline.auto_integrate_remote_sync import reclaim_target_worktree_enabled

        reconciliation = reconcile_target_onto_remote(
            repo_root,
            target,
            remote,
            reclaim_target_worktree=reclaim_target_worktree_enabled(config),
            rebase_stop_resolver=rebase_stop_resolver,
            conflict_resolution_config=config,
        )
        if not reconciliation.reconciled:
            return _PushOutcome(
                success=False,
                summary=reconciliation.reason,
                pushed=False,
                status=(
                    _remote_push_module.PushStatus.NON_FAST_FORWARD
                    if reconciliation.cleanly_aborted
                    else None
                ),
            )
    elif refresh == REFRESH_ORIGIN_AHEAD:
        from ralph.pipeline.auto_integrate_remote_client import fast_forward_target_to_remote

        observed = (
            remote_client.observe_remote_sha(repo_root, target, remote=remote)
            if remote_client is not None
            else None
        )
        from ralph.pipeline.resolution_outcome import ResolvedOutcome

        raw_outcome: object = fast_forward_target_to_remote(
            repo_root,
            target,
            remote,
            reclaim_target_worktree=False,
            remote_sha=observed,
        )
        if isinstance(raw_outcome, ResolvedOutcome):
            advanced, refusal = True, ""
        else:
            advanced, refusal = False, str(raw_outcome)
        if not advanced:
            return _PushOutcome(
                success=False,
                summary=f"remote ahead but the local target could not advance: {refusal}",
                pushed=False,
                status=_remote_push_module.PushStatus.NON_FAST_FORWARD,
            )
    return None


def _attempt_reconcile_and_push(
    *,
    repo_root: Path,
    target: str,
    remote: str,
    config: UnifiedConfig | None,
    reintegrate: Callable[[], bool] | None,
    rebase_stop_resolver: RebaseStopResolver | None,
    record: RebaseState | None = None,
    remote_client: RemoteClient | None = None,
) -> _PushOutcome:
    from ralph.pipeline.auto_integrate_remote_sync import (
        FETCH_TIMEOUT_SECONDS,
        push_single_remote,
    )

    client = remote_client or _default_remote_client()
    refresh = client.refresh_target(
        repo_root,
        target,
        timeout_seconds=FETCH_TIMEOUT_SECONDS,
        remote=remote,
    )
    refresh_outcome = _probe_refresh_outcome(refresh, remote, target)
    if refresh_outcome is not None:
        return refresh_outcome

    align_outcome = _align_target_with_remote(
        repo_root=repo_root,
        target=target,
        remote=remote,
        refresh=refresh,
        config=config,
        rebase_stop_resolver=rebase_stop_resolver,
        remote_client=remote_client,
    )
    if align_outcome is not None:
        return align_outcome
    if reintegrate is not None and not reintegrate():
        return _PushOutcome(
            success=False,
            summary="feature re-integration after remote reconciliation did not land",
            pushed=False,
        )
    push_record = (
        record.model_copy(update={"freshness_verdict": "verified", "fast_forwarded": True})
        if record is not None
        else RebaseState(fast_forwarded=True, freshness_verdict="verified")
    )
    typed_result, _ = push_single_remote(
        repo_root,
        target,
        remote=remote,
        record=push_record,
        remote_client=remote_client,
    )
    if typed_result is None:
        return _PushOutcome(
            success=False,
            summary="publication suppressed by state machine",
            pushed=False,
        )
    return _PushOutcome(
        success=typed_result.success,
        summary=typed_result.summary,
        pushed=typed_result.status is not _remote_push_module.PushStatus.MISSING_REMOTE,
        status=typed_result.status,
        created_remote_branch=typed_result.status is _remote_push_module.PushStatus.CREATED,
        lost_race=typed_result.lost_race,
    )
