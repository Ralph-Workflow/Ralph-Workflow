from __future__ import annotations

import re
import subprocess
import threading
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, cast

from git import GitError, Repo
from loguru import logger

from ralph.git.git_call_policy import GIT_CALL_FAILURES, classify_git_exception, quarantine_reason
from ralph.git.git_command_queue import (
    WorktreeLeaseHolder,
    end_agent_lease,
    is_lease_held,
    try_acquire_lease,
)
from ralph.git.git_run_result import GitOutcomeKind
from ralph.git.ignored_local_files import LocalFileNotSavedError, would_replace_ignored_files
from ralph.git.lock_recovery import (
    LockHolderCheck,
    check_lock_holder,
    git_lock_candidates,
    lock_identity,
    unlink_if_unchanged,
)
from ralph.git.merge import (
    WORKTREE_FOUND,
    WORKTREE_QUERY_FAILED,
    branch_sha,
    fast_forward_via_worktree,
    worktree_lookup,
)
from ralph.git.operations import find_main_worktree_root
from ralph.pipeline._auto_integrate_agent_phase import (
    AgentPhaseActivity,
    process_agent_phases,
    same_checkout,
)
from ralph.pipeline._integration_action import IntegrationAction
from ralph.pipeline._integration_owner_seam import decide_seam_action
from ralph.pipeline.auto_integrate_backoff import compute_retry_delay
from ralph.pipeline.auto_integrate_catchup_coordination import (
    RemoteSyncLease,
    remote_sync_interval_seconds,
    remote_sync_transaction,
)
from ralph.pipeline.auto_integrate_ff import (
    checkout_obstacle,
    fast_forward_target,
    tell_checkout_waits,
)
from ralph.pipeline.auto_integrate_record import read_record
from ralph.pipeline.auto_integrate_remote_sync import (
    FETCH_TIMEOUT_SECONDS,
    remote_sync_enabled,
    remote_target_name,
)
from ralph.pipeline.auto_integrate_sync import (
    REFRESH_ORIGIN_AHEAD,
    REFRESH_UNREACHABLE,
    refresh_target_from_remote,
)
from ralph.pipeline.catchup_local_copies import (
    INDEX_IN_USE,
    count_changed_files,
    find_local_copies,
    settle_matched_copies,
    stage_matched_copies,
)
from ralph.pipeline.integration_actions import default_clock
from ralph.pipeline.integration_attempt_ledger import AttemptLedger, AttemptLedgerState
from ralph.pipeline.integration_observation import InProgressKind, read_in_progress_kind
from ralph.pipeline.integration_owner import RecordFactOutcome
from ralph.pipeline.integration_preservation_bundle import prune_expired_preservation_bundles
from ralph.workspace.checkout_moves import record_checkout_move

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from git import Head

    from ralph.config.models import UnifiedConfig
    from ralph.git.lock_recovery import LockIdentity
    from ralph.pipeline.auto_integrate_ff import RemoteClient
    from ralph.pipeline.catchup_local_copies import LocalCopies
    from ralph.pipeline.conflict_resolution import RebaseStopResolver
    from ralph.pipeline.integration_actions import Clock

DEFAULT_CATCHUP_INTERVAL_SECONDS: float = 30.0

CATCHUP_DISABLED = "disabled"
CATCHUP_NO_TARGET = "no-target"
CATCHUP_NOT_ON_BRANCH = "not-on-branch"
CATCHUP_ON_TARGET = "on-target"
CATCHUP_DIRTY = "worktree-dirty"
CATCHUP_TARGET_UNREADABLE = "target-unreadable"
CATCHUP_HEAD_UNREADABLE = "head-unreadable"
CATCHUP_UP_TO_DATE = "up-to-date"
CATCHUP_DIVERGED = "diverged"
CATCHUP_DIVERGED_NOTICE = (
    "auto_integrate catch-up is waiting: this branch and the integration target both have new "
    "commits, so a fast-forward is not possible. No action is needed: Ralph Workflow combines "
    "them at the next integration, after this phase or, with uncommitted changes, after their "
    "commit."
)
CATCHUP_REFUSED = "refused"
CATCHUP_REMOTE_SKIPPED = "remote-skipped"
CATCHUP_FAST_FORWARDED = "fast-forwarded"

CATCHUP_DEFERRED_AGENT_PHASE = "deferred: an agent phase is active in this checkout"
CATCHUP_DEFERRED_LOCAL_EDITS = (
    "deferred: uncommitted edits overlap the incoming commit; retrying next tick"
)
CATCHUP_GIT_UNANSWERED = (
    "failed: git did not say which files have local edits; no file was touched, retrying next tick"
)
CATCHUP_IGNORED_FILE_WAITS = (
    "deferred: an ignored local file could not be saved; retrying next tick"
)
CATCHUP_INDEX_BUSY = (
    "deferred: another git command is using the index of this checkout; retrying next tick"
)
CATCHUP_INDEX_NOT_SET = "deferred: the index of this checkout could not be set; retrying next tick"
CATCHUP_DEFERRED_GIT_OPERATION = (
    "deferred: a git operation in this checkout belongs to the run, not to catch-up"
)

CATCHUP_REFUSED_AGENT_ACTIVE = "deferred: another mutation of this checkout holds its lease"
CATCHUP_LEASE_UNKNOWN = "failed: agent lease state is unknown"
CATCHUP_LEDGER_UNAVAILABLE = "failed: repository attempt ledger is unavailable"
CATCHUP_TIMEOUT = "failed: fast-forward timed out"
CATCHUP_KILLED = "failed: fast-forward was killed"
CATCHUP_UNKNOWN = "failed: fast-forward outcome is unknown"
CATCHUP_DEFEDITELY_FAILED = "failed: fast-forward definitely failed"
CATCHUP_LADDER_ESCALATED = "ladder: fast-forward quarantined after repeated attempts"

CATCHUP_LOCK_HELD = "refused: a git lock in this repository is held by a live process"
CATCHUP_LOCK_UNKNOWN = "failed: the owner of a git lock in this repository is unknown"
CATCHUP_LOCK_TIMEOUT = "failed: the check for the owner of a git lock ran out of time"
CATCHUP_LOCK_CHANGED = "deferred: a git lock in this repository changed while it was checked"

_CATCHUP_SETTLED_OUTCOMES = (
    CATCHUP_DISABLED,
    CATCHUP_NO_TARGET,
    CATCHUP_NOT_ON_BRANCH,
    CATCHUP_ON_TARGET,
    CATCHUP_UP_TO_DATE,
    CATCHUP_DIRTY,
    CATCHUP_REFUSED_AGENT_ACTIVE,
    CATCHUP_DEFERRED_LOCAL_EDITS,
    CATCHUP_DEFERRED_AGENT_PHASE,
    CATCHUP_IGNORED_FILE_WAITS,
)

DEFAULT_CATCHUP_STALL_WINDOW_SECONDS: float = 300.0

_CATCHUP_LEDGER_ACTION = "catchup_fast_forward"

type _LeaseVerdict = Literal["acquired", "held", "unknown"]


@dataclass
class CatchupLedgerFailureBudget:
    consecutive_failures: int = 0

    def record_failure(self) -> int:
        self.consecutive_failures += 1
        return self.consecutive_failures

    def record_success(self) -> None:
        self.consecutive_failures = 0


@dataclass(frozen=True)
class _CatchupObservation:
    target: str
    current: str
    target_sha: str
    current_sha: str

    @property
    def signature(self) -> str:
        t, h = self.target, self.current
        return f"catchup|target={t}@{self.target_sha}|head={h}@{self.current_sha}"

    @property
    def summary(self) -> str:
        return f"target={self.target}@{self.target_sha}; head={self.current}@{self.current_sha}"


def _current_branch_name(root: Path) -> str | None:
    repo: Repo | None = None
    try:
        repo = Repo(root)
        return repo.active_branch.name
    except (GitError, AttributeError, TypeError, OSError, RuntimeError, ValueError, KeyError):
        return None
    finally:
        _close_repo(repo)


def resolve_integration_target(config: UnifiedConfig, root: Path) -> str | None:
    try:
        configured: object = object.__getattribute__(config.general, "auto_integrate_target")
    except AttributeError:
        configured = None
    if not isinstance(configured, str) or not configured:
        return None
    sha, query_ok = observe_branch_sha(root, configured)
    return configured if query_ok and sha is not None else None


def _local_head(repo: Repo, name: str) -> Head | None:
    try:
        return next((head for head in repo.heads if head.name == name), None)
    except (GitError, OSError, RuntimeError, ValueError, KeyError):
        return None


def observe_branch_sha(root: Path, name: str) -> tuple[str | None, bool]:
    repo: Repo | None = None
    try:
        repo = Repo(root)
        head = _local_head(repo, name)
        if head is None:
            return None, True
        return head.commit.hexsha, True
    except (GitError, OSError, RuntimeError, ValueError, KeyError):
        return None, False
    finally:
        _close_repo(repo)


def is_ancestor(root: Path, ancestor_sha: str, descendant_sha: str) -> bool:
    repo: Repo | None = None
    try:
        repo = Repo(root)
        return repo.is_ancestor(repo.commit(ancestor_sha), repo.commit(descendant_sha))
    except (GitError, OSError, RuntimeError, ValueError, KeyError):
        return False
    finally:
        _close_repo(repo)


def _worktree_is_clean(root: Path) -> bool:
    repo: Repo | None = None
    try:
        repo = Repo(root)
        status_out = cast("str", repo.git.status("--porcelain", "--untracked-files=no"))
        return not status_out.strip()
    except (GitError, OSError, RuntimeError, ValueError, KeyError):
        return False
    finally:
        _close_repo(repo)


def _close_repo(repo: Repo | None) -> None:
    if repo is not None:
        with suppress(Exception):
            repo.close()


def _abandoned_locks(root: Path) -> tuple[tuple[Path, LockIdentity], ...] | str:
    repo: Repo | None = None
    try:
        repo = Repo(root)
        git_dir = Path(repo.git_dir)
        common_dir = Path(repo.common_dir)
    except (GitError, AttributeError, TypeError, OSError, RuntimeError, ValueError, KeyError):
        return ()
    finally:
        _close_repo(repo)
    abandoned: list[tuple[Path, LockIdentity]] = []
    for lock_path in git_lock_candidates(git_dir, common_dir, include_sibling_worktrees=False):
        identity = lock_identity(lock_path)
        if identity is None:
            continue
        try:
            check = check_lock_holder(lock_path, git_dir, common_dir)
        except (OSError, RuntimeError, ValueError, KeyError):
            check = LockHolderCheck("unknown")
        if check.verdict != "dead":
            return _lock_refusal(check, _lock_name(lock_path, git_dir, common_dir))
        abandoned.append((lock_path, identity))
    return tuple(abandoned)


def _lock_name(lock_path: Path, git_dir: Path, common_dir: Path) -> str:
    for base in (git_dir, common_dir):
        if lock_path.is_relative_to(base):
            return str(lock_path.relative_to(base))
    return lock_path.name


def _lock_refusal(check: LockHolderCheck, lock_name: str) -> str:
    if check.verdict == "live":
        return f"{CATCHUP_LOCK_HELD}; lock={lock_name}"
    reason = (
        CATCHUP_LOCK_UNKNOWN
        if check.timed_out_after_s is None
        else f"{CATCHUP_LOCK_TIMEOUT} after {check.timed_out_after_s:.1f}s"
    )
    return f"{reason}; lock={lock_name}; checked again in {DEFAULT_CATCHUP_INTERVAL_SECONDS:.0f}s"


def _remove_abandoned_locks(abandoned: tuple[tuple[Path, LockIdentity], ...]) -> str:
    removed: list[Path] = []
    for lock_path, identity in abandoned:
        if lock_identity(lock_path) is None:
            continue
        try:
            unchanged = unlink_if_unchanged(lock_path, identity)
        except OSError:
            unchanged = False
        if not unchanged:
            return f"{CATCHUP_LOCK_CHANGED}; lock={lock_path.name}"
        removed.append(lock_path)
    if removed:
        logger.warning(
            "auto_integrate catch-up: recovered a stale git lock; locks={}",
            ",".join(path.name for path in removed),
        )
    return ""


def attempt_catchup_fast_forward(
    config: UnifiedConfig | None,
    root: Path,
    *,
    target: str | None = None,
    remote: str | None = None,
    remote_client: RemoteClient | None = None,
    ledger: AttemptLedger | None = None,
    clock: Clock | None = None,
    jitter: Callable[[], float] | None = None,
    ledger_failure_budget: CatchupLedgerFailureBudget | None = None,
    agent_phases: AgentPhaseActivity | None = None,
) -> str:
    if not _catchup_enabled(config):
        return CATCHUP_DISABLED
    if config is None:
        raise RuntimeError("config is None")
    remote_enabled = remote_sync_enabled(config)
    current = _current_branch_name(root)
    if current is None and not remote_enabled:
        return CATCHUP_NOT_ON_BRANCH
    resolved_target = target if target is not None else resolve_integration_target(config, root)
    if resolved_target is None:
        return CATCHUP_NO_TARGET
    effective_clock = clock if clock is not None else default_clock()
    phases = agent_phases if agent_phases is not None else process_agent_phases()
    remote_outcome: str | None = None
    if remote_enabled:
        remote_outcome = _synchronize_remote_target(
            config,
            root,
            resolved_target,
            remote=remote,
            remote_client=remote_client,
            ledger=ledger,
            clock=effective_clock,
            jitter=jitter,
            ledger_failure_budget=ledger_failure_budget,
            agent_phases=phases,
        )
    remote_failed = remote_outcome not in (None, CATCHUP_FAST_FORWARDED)
    if remote_failed or current is None or current == resolved_target:
        return remote_outcome or (CATCHUP_NOT_ON_BRANCH if current is None else CATCHUP_ON_TARGET)
    if _git_operation_in_progress(root):
        return CATCHUP_DEFERRED_GIT_OPERATION
    seam_remote = remote if isinstance(remote, str) and remote else remote_target_name(config)
    return _fast_forward_if_strictly_behind(
        root,
        resolved_target,
        current,
        remote=seam_remote,
        ledger=ledger,
        clock=effective_clock,
        jitter=jitter,
        ledger_failure_budget=ledger_failure_budget,
        agent_phases=phases,
    )


class _ClockThatNeverWaits:
    def now(self) -> float:
        return default_clock().now()

    def sleep(self, seconds: float) -> None:
        del seconds


def catch_up_before_an_agent(config: UnifiedConfig, root: Path, role: str | None) -> None:
    if role != "execution" or not _catchup_enabled(config):
        return
    try:
        current = _current_branch_name(root)
        target = resolve_integration_target(config, root)
        if current is None or target is None or current == target:
            return
        outcome = _fast_forward_if_strictly_behind(
            root,
            target,
            current,
            remote=remote_target_name(config),
            clock=_ClockThatNeverWaits(),
            before_an_agent=True,
        )
    except _TICK_FAILURES as exc:
        outcome = _tick_failure_outcome(exc)
    if outcome == CATCHUP_FAST_FORWARDED:
        logger.info("auto_integrate catch-up: the next agent starts on the newest {}", target)
    else:
        logger.debug("auto_integrate catch-up before an agent: {}", outcome)


def _catchup_enabled(config: UnifiedConfig | None) -> bool:
    if config is None:
        return False
    try:
        enabled_raw: object = object.__getattribute__(config.general, "auto_integrate_enabled")
    except AttributeError:
        enabled_raw = True
    return isinstance(enabled_raw, bool) and enabled_raw


def _repository_ledger(root: Path) -> AttemptLedger:
    repo: Repo | None = None
    try:
        repo = Repo(root, search_parent_directories=True)
        common_dir = Path(repo.common_dir).resolve()
        return AttemptLedger(root, common_dir=common_dir)
    finally:
        _close_repo(repo)


@contextmanager
def _mutation_lease(root: Path) -> Iterator[_LeaseVerdict]:
    try:
        if is_lease_held(root):
            yield "held"
            return
        lease = try_acquire_lease(
            root,
            holder=WorktreeLeaseHolder(name="auto-integrate-catchup"),
        )
    except (GitError, OSError, RuntimeError, ValueError, KeyError):
        yield "unknown"
        return
    if lease is None:
        yield "held"
        return
    try:
        yield "acquired"
    finally:
        try:
            end_agent_lease(lease)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            logger.warning(
                "auto_integrate catch-up lease release failed: {}",
                exc,
            )


def _lease_failure(verdict: _LeaseVerdict) -> str:
    if verdict == "held":
        return CATCHUP_REFUSED_AGENT_ACTIVE
    return CATCHUP_LEASE_UNKNOWN


def _classify_fast_forward_result(result: bool) -> GitOutcomeKind:
    return GitOutcomeKind.SUCCEEDED if result else GitOutcomeKind.FAILED


def _classify_git_exception(exc: Exception) -> GitOutcomeKind:
    return classify_git_exception(exc).kind


_FAILURE_REASONS: dict[GitOutcomeKind, str] = {
    GitOutcomeKind.SUCCEEDED: CATCHUP_FAST_FORWARDED,
    GitOutcomeKind.FAILED: CATCHUP_DEFEDITELY_FAILED,
    GitOutcomeKind.TIMED_OUT: CATCHUP_TIMEOUT,
    GitOutcomeKind.KILLED: CATCHUP_KILLED,
    GitOutcomeKind.UNKNOWN: CATCHUP_UNKNOWN,
}


_TICK_FAILURES: tuple[type[Exception], ...] = (*GIT_CALL_FAILURES, GitError)


def _tick_failure_outcome(exc: Exception) -> str:
    return _FAILURE_REASONS[_classify_git_exception(exc)]


def _failure_reason(kind: GitOutcomeKind, observation: str) -> str:
    reason = _FAILURE_REASONS[kind]
    return reason if kind == GitOutcomeKind.SUCCEEDED else f"{reason}; {observation}"


def _backoff_after_failure(
    clock: Clock,
    attempt_count: int,
    *,
    jitter: Callable[[], float] | None,
) -> None:
    try:
        delay = compute_retry_delay(attempt_count, jitter=jitter)
        clock.sleep(delay)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning(
            "auto_integrate catch-up backoff failed (attempt {}): {}",
            attempt_count,
            exc,
        )


def _ledger_failure_outcome(
    signature: str,
    observation: str,
    failure_budget: CatchupLedgerFailureBudget | None,
    clock: Clock | None,
    jitter: Callable[[], float] | None,
) -> tuple[int, str]:
    count = failure_budget.record_failure() if failure_budget is not None else 1
    if clock is not None:
        _backoff_after_failure(clock, count, jitter=jitter)
    if quarantine_reason("mutation", signature, same_state_attempts=count) is not None:
        return count, (
            f"{CATCHUP_LADDER_ESCALATED}; cause={CATCHUP_LEDGER_UNAVAILABLE}; "
            f"attempts={count}; {observation}"
        )
    return count, f"{CATCHUP_LEDGER_UNAVAILABLE}; attempts={count}; {observation}"


def _escalation(state: AttemptLedgerState, signature: str, observation: str) -> str:
    prior_count = state.repeat_counts.get((signature, _CATCHUP_LEDGER_ACTION), 0)
    if quarantine_reason("mutation", signature, same_state_attempts=prior_count) is None:
        return ""
    return f"{CATCHUP_LADDER_ESCALATED}; rung={state.rung.value}; {observation}"


def _charge_attempt(
    root: Path,
    ledger: AttemptLedger | None,
    signature: str,
    observation: str,
    *,
    failure_budget: CatchupLedgerFailureBudget | None = None,
    clock: Clock | None = None,
    jitter: Callable[[], float] | None = None,
) -> tuple[int, str]:
    try:
        effective_ledger = ledger if ledger is not None else _repository_ledger(root)
        state = effective_ledger.read()
        escalated = _escalation(state, signature, observation)
        if escalated:
            return state.repeat_counts.get((signature, _CATCHUP_LEDGER_ACTION), 0), escalated
        charged = effective_ledger.charge(
            signature,
            _CATCHUP_LEDGER_ACTION,
            is_unknown=False,
        )
    except (OSError, RuntimeError, ValueError, KeyError):
        return _ledger_failure_outcome(signature, observation, failure_budget, clock, jitter)
    if failure_budget is not None:
        failure_budget.record_success()
    return charged.repeat_counts.get((signature, _CATCHUP_LEDGER_ACTION), 0), ""


def _synchronize_remote_target(
    config: UnifiedConfig,
    root: Path,
    target: str,
    *,
    remote: str | None = None,
    remote_client: RemoteClient | None = None,
    ledger: AttemptLedger | None = None,
    clock: Clock | None = None,
    jitter: Callable[[], float] | None = None,
    ledger_failure_budget: CatchupLedgerFailureBudget | None = None,
    agent_phases: AgentPhaseActivity | None = None,
) -> str | None:

    chosen_remote = remote if isinstance(remote, str) and remote else remote_target_name(config)
    effective_clock = clock if clock is not None else default_clock()
    with remote_sync_transaction(
        root, chosen_remote, target, interval_seconds=remote_sync_interval_seconds(config)
    ) as lease:
        if lease is None:
            return CATCHUP_REMOTE_SKIPPED
        with _mutation_lease(root) as lease_verdict:
            if lease_verdict != "acquired":
                return _lease_failure(lease_verdict)
            return _refresh_remote_target(
                root,
                target,
                chosen_remote,
                lease=lease,
                remote_client=remote_client,
                ledger=ledger,
                clock=effective_clock,
                jitter=jitter,
                ledger_failure_budget=ledger_failure_budget,
                agent_phases=agent_phases,
            )


def _refresh_remote_target(
    root: Path,
    target: str,
    remote: str,
    *,
    lease: RemoteSyncLease,
    remote_client: RemoteClient | None,
    ledger: AttemptLedger | None,
    clock: Clock,
    jitter: Callable[[], float] | None,
    ledger_failure_budget: CatchupLedgerFailureBudget | None = None,
    agent_phases: AgentPhaseActivity | None = None,
) -> str | None:

    if not lease.fetch_allowed:
        if not _cached_remote_strictly_ahead(root, remote, target, remote_client=remote_client):
            return None
    else:
        if remote_client is not None:
            outcome = remote_client.refresh_target(
                root,
                target,
                timeout_seconds=FETCH_TIMEOUT_SECONDS,
                remote=remote,
            )
        else:
            outcome = refresh_target_from_remote(
                root,
                target,
                timeout_seconds=FETCH_TIMEOUT_SECONDS,
                remote=remote,
            )
        if outcome == REFRESH_UNREACHABLE:
            return CATCHUP_REMOTE_SKIPPED
        try:
            lease.record_fetch()
        except OSError:
            return CATCHUP_REMOTE_SKIPPED
        if outcome != REFRESH_ORIGIN_AHEAD:
            return None
    return _advance_target_to_remote(
        root,
        remote,
        target,
        remote_client=remote_client,
        ledger=ledger,
        clock=clock,
        jitter=jitter,
        ledger_failure_budget=ledger_failure_budget,
        agent_phases=agent_phases,
    )


def _cached_remote_strictly_ahead(
    root: Path,
    remote: str,
    target: str,
    *,
    remote_client: RemoteClient | None,
) -> bool:
    if remote_client is not None and hasattr(remote_client, "observe_remote_sha"):
        remote_sha = remote_client.observe_remote_sha(root, target, remote=remote)
    else:
        remote_sha = observe_remote_target_sha(root, remote, target)
    local_sha, local_ok = observe_branch_sha(root, target)
    if remote_sha is None or not local_ok or local_sha is None or local_sha == remote_sha:
        return False
    return is_ancestor(root, local_sha, remote_sha)


def _observe_remote_target(
    root: Path,
    remote: str,
    target: str,
    *,
    remote_client: RemoteClient | None,
    agent_phases: AgentPhaseActivity,
) -> tuple[str | None, str]:

    if remote_client is not None and hasattr(remote_client, "observe_remote_sha"):
        remote_sha = remote_client.observe_remote_sha(root, target, remote=remote)
    else:
        remote_sha = observe_remote_target_sha(root, remote, target)
    if remote_sha is None:
        return None, f"{CATCHUP_DEFEDITELY_FAILED}; target={target}@{remote}"
    primary_root = find_main_worktree_root(root)
    verdict, owner = worktree_lookup(primary_root, target)
    if verdict == WORKTREE_QUERY_FAILED:
        return None, f"{CATCHUP_UNKNOWN}; target={target}@{remote}"
    del agent_phases
    if verdict == WORKTREE_FOUND and owner is not None and _git_operation_in_progress(owner):
        return None, CATCHUP_DEFERRED_GIT_OPERATION
    return remote_sha, ""


def _advance_target_to_remote(
    root: Path,
    remote: str,
    target: str,
    *,
    remote_client: RemoteClient | None = None,
    ledger: AttemptLedger | None = None,
    clock: Clock | None = None,
    jitter: Callable[[], float] | None = None,
    ledger_failure_budget: CatchupLedgerFailureBudget | None = None,
    agent_phases: AgentPhaseActivity | None = None,
) -> str | None:

    phases = agent_phases if agent_phases is not None else process_agent_phases()
    with phases.mutation_window():
        return _advance_observed_target(
            root,
            remote,
            target,
            remote_client=remote_client,
            ledger=ledger,
            clock=clock,
            jitter=jitter,
            ledger_failure_budget=ledger_failure_budget,
            agent_phases=phases,
        )


def _advance_observed_target(
    root: Path,
    remote: str,
    target: str,
    *,
    remote_client: RemoteClient | None,
    ledger: AttemptLedger | None,
    clock: Clock | None,
    jitter: Callable[[], float] | None,
    ledger_failure_budget: CatchupLedgerFailureBudget | None,
    agent_phases: AgentPhaseActivity,
) -> str | None:
    remote_sha, observe_reason = _observe_remote_target(
        root,
        remote,
        target,
        remote_client=remote_client,
        agent_phases=agent_phases,
    )
    if remote_sha is None:
        return observe_reason
    signature = f"catchup-target|remote={remote}|target={target}@{remote_sha}"
    observation = f"target={target}@{remote_sha}; remote={remote}@{remote_sha}"
    effective_clock = clock if clock is not None else default_clock()
    refusal = _attempt_refusal(
        root,
        ledger,
        signature,
        observation,
        failure_budget=ledger_failure_budget,
        clock=effective_clock,
        jitter=jitter,
    )
    if refusal:
        return refusal

    def charge() -> int:
        return _charge_attempt(
            root,
            ledger,
            signature,
            observation,
            failure_budget=ledger_failure_budget,
            clock=effective_clock,
            jitter=jitter,
        )[0]

    try:
        from ralph.pipeline.resolution_outcome import (
            ResolvedOutcome,
            is_stop_resolution_outcome,
            stop_resolution_outcome_reason,
        )

        outcome = fast_forward_target(
            root,
            target,
            remote_sha,
            reclaim_target_worktree=False,
        )
        if isinstance(outcome, ResolvedOutcome):
            advanced = True
            refusal_reason = ""
        elif is_stop_resolution_outcome(outcome):
            advanced = False
            refusal_reason = stop_resolution_outcome_reason(outcome)
        else:
            advanced = False
            refusal_reason = str(outcome)
    except (
        subprocess.SubprocessError,
        GitError,
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
    ) as exc:
        kind = _classify_git_exception(exc)
        attempt_count = charge()
        if kind != GitOutcomeKind.FAILED:
            _backoff_after_failure(effective_clock, attempt_count, jitter=jitter)
        return _failure_reason(kind, observation)
    if advanced:
        return CATCHUP_FAST_FORWARDED
    obstacle = checkout_obstacle(refusal_reason)
    if obstacle:
        tell_checkout_waits(root, target, obstacle, f"{remote}/{target} has newer commits")
        return None
    charge()
    return f"{CATCHUP_DEFEDITELY_FAILED}; {refusal_reason or outcome}"


def observe_remote_target_sha(root: Path, remote: str, target: str) -> str | None:
    try:
        return branch_sha(root, f"refs/remotes/{remote}/{target}")
    except GIT_CALL_FAILURES:
        return None


def _mutation_refusal(
    root: Path, target: str, current: str, *, remote: str | None, agent_active: bool
) -> str:

    del agent_active
    if _git_operation_in_progress(root):
        return CATCHUP_DEFERRED_GIT_OPERATION
    if not _still_safe_to_merge(root, current):
        return CATCHUP_REFUSED
    if (root / ".git").exists():
        action = decide_seam_action(
            root,
            record=read_record(root),
            agent_active=False,
            target=target,
            remote=remote,
            count_uncommitted_changes=False,
        )
        if isinstance(action, RecordFactOutcome):
            return f"{CATCHUP_REFUSED}; owner escalated {action.value} through the cleanup ladder"
        if action is IntegrationAction.RESOLVE_ACTIVE_OPERATION:
            return f"{CATCHUP_REFUSED}; owner required {action.value}"
    return ""


def _fast_forward_if_strictly_behind(
    root: Path,
    target: str,
    current: str,
    *,
    remote: str | None = None,
    ledger: AttemptLedger | None = None,
    clock: Clock | None = None,
    jitter: Callable[[], float] | None = None,
    ledger_failure_budget: CatchupLedgerFailureBudget | None = None,
    agent_phases: AgentPhaseActivity | None = None,
    before_an_agent: bool = False,
) -> str:

    phases = agent_phases if agent_phases is not None else process_agent_phases()
    observation, skip_reason = _observe_strictly_behind(root, target, current)
    if observation is None:
        return skip_reason
    effective_clock = clock if clock is not None else default_clock()
    abandoned = () if _checkout_is_busy(root) else _abandoned_locks(root)
    if isinstance(abandoned, str):
        _backoff_after_failure(effective_clock, 1, jitter=jitter)
        return abandoned
    with _mutation_lease(root) as lease_verdict, phases.mutation_window():
        if lease_verdict != "acquired":
            logger.debug(
                "auto_integrate catch-up tick deferred: {}; {}",
                _lease_failure(lease_verdict),
                observation.summary,
            )
            return _lease_failure(lease_verdict)
        left_to_others = _refusal_before_an_agent(root, observation) if before_an_agent else ""
        if left_to_others:
            return left_to_others
        copies, refusal = _copies_or_refusal(
            root, observation, abandoned, remote=remote, agent_active=phases.is_active(root)
        )
        if copies is None:
            return refusal
        return _advance_checkout(
            root,
            observation,
            copies,
            ledger=ledger,
            ledger_failure_budget=ledger_failure_budget,
            clock=effective_clock,
            jitter=jitter,
        )


def _refusal_before_an_agent(root: Path, observation: _CatchupObservation) -> str:
    if read_record(root) is not None:
        return CATCHUP_REFUSED
    if would_replace_ignored_files(root, observation.target_sha):
        return CATCHUP_IGNORED_FILE_WAITS
    return ""


def _advance_checkout(
    root: Path,
    observation: _CatchupObservation,
    copies: LocalCopies,
    *,
    ledger: AttemptLedger | None,
    ledger_failure_budget: CatchupLedgerFailureBudget | None,
    clock: Clock,
    jitter: Callable[[], float] | None,
) -> str:
    escalated = _attempt_refusal(
        root,
        ledger,
        observation.signature,
        observation.summary,
        failure_budget=ledger_failure_budget,
        clock=clock,
        jitter=jitter,
    )
    if escalated:
        return escalated
    try:
        refusal = _index_refusal(stage_matched_copies(root, copies))
        if refusal:
            return refusal
        attempt_count, charge_reason = _charge_attempt(
            root,
            ledger,
            observation.signature,
            observation.summary,
            failure_budget=ledger_failure_budget,
            clock=clock,
            jitter=jitter,
        )
        if charge_reason:
            return charge_reason
        return _execute_fast_forward(
            root,
            observation,
            copies,
            attempt_count=attempt_count,
            clock=clock,
            jitter=jitter,
        )
    finally:
        settle_matched_copies(root)


def _checkout_is_busy(root: Path) -> bool:
    try:
        return is_lease_held(root) or _git_operation_in_progress(root)
    except (GitError, OSError, RuntimeError, ValueError, KeyError):
        return True


def _copies_or_refusal(
    root: Path,
    observation: _CatchupObservation,
    abandoned: tuple[tuple[Path, LockIdentity], ...],
    *,
    remote: str | None,
    agent_active: bool,
) -> tuple[LocalCopies | None, str]:
    refusal = _remove_abandoned_locks(abandoned) or _mutation_refusal(
        root, observation.target, observation.current, remote=remote, agent_active=agent_active
    )
    if refusal:
        return None, refusal
    copies = (
        find_local_copies(root, observation.current_sha, observation.target_sha)
        if settle_matched_copies(root)
        else None
    )
    if copies is None:
        return None, CATCHUP_GIT_UNANSWERED
    if not copies.edited:
        if copies.unsaved:
            return None, CATCHUP_IGNORED_FILE_WAITS
        return copies, ""
    logger.debug(
        "auto_integrate catch-up tick deferred: {} ({}); {}",
        CATCHUP_DEFERRED_LOCAL_EDITS,
        ", ".join(copies.edited[:5]),
        observation.summary,
    )
    return None, CATCHUP_DEFERRED_LOCAL_EDITS


def settle_interrupted_catchup(root: Path) -> None:
    with _mutation_lease(root) as lease_verdict:
        if lease_verdict == "acquired" and not settle_matched_copies(root):
            logger.warning(
                "auto_integrate catch-up: git did not answer while the index of {} was being "
                "put back; the next catch-up tries again",
                root,
            )


def _attempt_refusal(
    root: Path,
    ledger: AttemptLedger | None,
    signature: str,
    observation: str,
    *,
    failure_budget: CatchupLedgerFailureBudget | None,
    clock: Clock,
    jitter: Callable[[], float] | None,
) -> str:
    try:
        state = (ledger if ledger is not None else _repository_ledger(root)).read()
    except (OSError, RuntimeError, ValueError, KeyError):
        return _ledger_failure_outcome(signature, observation, failure_budget, clock, jitter)[1]
    return _escalation(state, signature, observation)


def _index_refusal(reason: str) -> str:
    if reason in {"", INDEX_IN_USE}:
        return CATCHUP_INDEX_BUSY if reason else ""
    return f"{CATCHUP_INDEX_NOT_SET}: {reason}"


def _execute_fast_forward(
    root: Path,
    observation: _CatchupObservation,
    copies: LocalCopies,
    *,
    attempt_count: int,
    clock: Clock,
    jitter: Callable[[], float] | None,
) -> str:
    try:
        merged = fast_forward_via_worktree(root, observation.target_sha)
    except LocalFileNotSavedError:
        return CATCHUP_IGNORED_FILE_WAITS
    except (
        subprocess.SubprocessError,
        GitError,
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
    ) as exc:
        kind = _classify_git_exception(exc)
        if kind != GitOutcomeKind.FAILED:
            _backoff_after_failure(clock, attempt_count, jitter=jitter)
        return _failure_reason(kind, observation.summary)
    kind = _classify_fast_forward_result(merged)
    if kind == GitOutcomeKind.SUCCEEDED and copies.incoming:
        logger.info(
            "auto_integrate catch-up: kept {} uncommitted file(s) that already matched the "
            "incoming commit",
            len(copies.incoming),
        )
    if kind == GitOutcomeKind.SUCCEEDED:
        record_checkout_move(
            root,
            observation.current_sha,
            observation.target_sha,
            lambda old, new: count_changed_files(root, old, new),
        )
    return _failure_reason(kind, observation.summary)


def _git_operation_in_progress(root: Path) -> bool:
    kind = read_in_progress_kind(root)
    return kind.is_known_good and kind.value is not InProgressKind.NONE


def _still_safe_to_merge(root: Path, expected_branch: str) -> bool:
    repo: Repo | None = None
    try:
        repo = Repo(root)
        git_dir = Path(repo.git_dir)
        if (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists():
            return False
        return repo.active_branch.name == expected_branch
    except (OSError, RuntimeError, ValueError, KeyError):
        return False
    finally:
        _close_repo(repo)


def _observe_strictly_behind(
    root: Path,
    target: str,
    current: str,
) -> tuple[_CatchupObservation | None, str]:

    target_sha, target_ok = observe_branch_sha(root, target)
    if not target_ok or target_sha is None:
        return None, CATCHUP_TARGET_UNREADABLE
    current_sha, current_ok = observe_branch_sha(root, current)
    if not current_ok or current_sha is None:
        return None, CATCHUP_HEAD_UNREADABLE
    if current_sha == target_sha:
        return None, CATCHUP_UP_TO_DATE
    if not is_ancestor(root, current_sha, target_sha):
        if is_ancestor(root, target_sha, current_sha):
            return None, CATCHUP_UP_TO_DATE
        return None, CATCHUP_DIVERGED
    obs = _CatchupObservation(target, current, target_sha, current_sha)
    return obs, ""


@dataclass(frozen=True)
class _CatchupStallState:
    cause: str
    elapsed_seconds: float
    window_seconds: float


_STOP_JOIN_TIMEOUT_SECONDS: Final[float] = 30.0


_SECONDS_IN_A_REASON = re.compile(r"\b\d+(\.\d+)?s\b")


def _same_reason(reason: str, earlier: str | None) -> bool:
    return earlier is not None and _SECONDS_IN_A_REASON.sub("", reason) == _SECONDS_IN_A_REASON.sub(
        "", earlier
    )


class AutoIntegrateCatchupWorker:
    def __init__(
        self,
        config: UnifiedConfig,
        root: Path,
        *,
        interval_seconds: float = DEFAULT_CATCHUP_INTERVAL_SECONDS,
        tick: Callable[[], str] | None = None,
        wait: Callable[[float], bool] | None = None,
        remote_client: RemoteClient | None = None,
        rebase_stop_resolver: RebaseStopResolver | None = None,
        ledger: AttemptLedger | None = None,
        clock: Clock | None = None,
        jitter: Callable[[], float] | None = None,
        stall_window_seconds: float = DEFAULT_CATCHUP_STALL_WINDOW_SECONDS,
        agent_phases: AgentPhaseActivity | None = None,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        if stall_window_seconds <= 0:
            raise ValueError("stall_window_seconds must be positive")
        self._config = config
        self._root = root
        self._interval = float(interval_seconds)
        self._remote_client = remote_client
        self._rebase_stop_resolver = rebase_stop_resolver
        self._ledger = ledger
        self._ledger_failure_budget = CatchupLedgerFailureBudget()
        self._clock = clock
        self._effective_clock = clock if clock is not None else default_clock()
        self._jitter = jitter
        self._agent_phases = agent_phases if agent_phases is not None else process_agent_phases()
        self._stall_window = float(stall_window_seconds)
        self._last_progress_at = self._effective_clock.now()
        self._last_warned_failure: str | None = None
        self._stall_state: _CatchupStallState | None = None
        self._publication_held_since: float | None = None
        self._publication_starvation_warned = False
        self._tick: Callable[[], str] = tick if tick is not None else self._default_tick
        self._stop_event = threading.Event()
        self._wait = wait if wait is not None else self._stop_event.wait
        self._thread: threading.Thread | None = None

    def _default_tick(self) -> str:
        return attempt_catchup_fast_forward(
            self._config,
            self._root,
            remote_client=self._remote_client,
            ledger=self._ledger,
            clock=self._clock,
            jitter=self._jitter,
            ledger_failure_budget=self._ledger_failure_budget,
            agent_phases=self._agent_phases,
        )

    @property
    def agent_phases(self) -> AgentPhaseActivity:
        return self._agent_phases

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        thread = threading.Thread(
            target=self.run,
            name="ralph-auto-integrate-catchup",
            daemon=True,
        )
        self._thread = thread
        thread.start()

    def stop(self, *, join_timeout_seconds: float = _STOP_JOIN_TIMEOUT_SECONDS) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is None or thread is threading.current_thread():
            return
        thread.join(timeout=join_timeout_seconds)
        if thread.is_alive():
            logger.warning(
                "auto_integrate catch-up worker still finishing a tick {:.0f}s after stop",
                join_timeout_seconds,
            )

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def stall_state(self) -> _CatchupStallState | None:
        return self._stall_state

    def _record_progress(self, outcome: str) -> None:
        now = self._effective_clock.now()
        if outcome == CATCHUP_FAST_FORWARDED or outcome in _CATCHUP_SETTLED_OUTCOMES:
            self._last_progress_at = now
            self._stall_state = None
            return
        elapsed = max(0.0, now - self._last_progress_at)
        if elapsed < self._stall_window:
            return
        previous = self._stall_state
        self._stall_state = _CatchupStallState(outcome, elapsed, self._stall_window)
        if previous is not None and _same_reason(outcome, previous.cause):
            return
        if outcome == CATCHUP_DIVERGED:
            logger.info(CATCHUP_DIVERGED_NOTICE)
            return
        logger.warning(
            "auto_integrate catch-up STALLED: no progress for {:.1f}s (window {:.1f}s); cause: {}",
            elapsed,
            self._stall_window,
            outcome,
        )

    def run(self) -> None:
        while not self._wait(self._interval):
            self._tick_once()

    def _record_tick_failure(self, stage: str, exc: Exception) -> None:
        outcome = _tick_failure_outcome(exc)
        logger.warning(
            "auto_integrate catch-up {} failed: {}: {}: {}",
            stage,
            outcome,
            type(exc).__name__,
            exc,
        )
        self._record_progress(outcome)

    def _tick_once(self) -> None:
        try:
            outcome = self._tick()
        except _TICK_FAILURES as exc:
            self._record_tick_failure("tick", exc)
            return
        self._record_progress(outcome)
        if (
            self._config is not None
            and outcome is not None
            and outcome
            not in {
                CATCHUP_DISABLED,
                CATCHUP_NO_TARGET,
                CATCHUP_NOT_ON_BRANCH,
                CATCHUP_REFUSED_AGENT_ACTIVE,
                CATCHUP_REFUSED,
            }
            and not outcome.startswith(("failed:", "ladder:"))
        ):
            try:
                self._publish_after_tick()
            except _TICK_FAILURES as exc:
                self._record_tick_failure("publication tick", exc)
        failing = outcome.startswith(("failed:", "ladder:")) or outcome == CATCHUP_REFUSED
        if outcome == CATCHUP_FAST_FORWARDED:
            logger.info("auto_integrate catch-up: fast-forwarded the checkout onto the target")
        elif outcome == CATCHUP_REFUSED_AGENT_ACTIVE:
            logger.debug("auto_integrate catch-up tick deferred: {}", outcome)
        elif failing and not _same_reason(outcome, self._last_warned_failure):
            logger.warning("auto_integrate catch-up tick failed: {}", outcome)
        elif failing:
            logger.debug("auto_integrate catch-up tick still failing: {}", outcome)
        self._last_warned_failure = outcome if failing else None

    def _publication_window(self, target: str) -> AbstractContextManager[None] | None:
        try:
            verdict, owner = worktree_lookup(find_main_worktree_root(self._root), target)
        except (GitError, OSError, RuntimeError, ValueError, KeyError):
            verdict, owner = WORKTREE_QUERY_FAILED, None
        if verdict == WORKTREE_FOUND and owner is not None:
            if self._agent_phases.is_active(owner):
                return None
            if same_checkout(owner, self._root):
                return self._agent_phases.mutation_window()
        elif verdict == WORKTREE_QUERY_FAILED:
            if self._agent_phases.is_active(self._root):
                return None
            return self._agent_phases.mutation_window()
        return nullcontext()

    def _target_checkout(self, target: str) -> Path:
        try:
            verdict, owner = worktree_lookup(find_main_worktree_root(self._root), target)
        except (GitError, OSError, RuntimeError, ValueError, KeyError):
            return self._root
        return owner if verdict == WORKTREE_FOUND and owner is not None else self._root

    def _defer_publication(self, reason: str) -> None:
        now = self._effective_clock.now()
        if self._publication_held_since is None:
            self._publication_held_since = now
        held_for = now - self._publication_held_since
        if reason != CATCHUP_REFUSED_AGENT_ACTIVE or (
            held_for >= self._stall_window and not self._publication_starvation_warned
        ):
            self._publication_starvation_warned = reason == CATCHUP_REFUSED_AGENT_ACTIVE
            logger.warning(
                "auto_integrate catch-up publication deferred for {:.0f}s: {}", held_for, reason
            )
            return
        logger.debug("auto_integrate catch-up publication deferred: {}", reason)

    def _publish_after_tick(self) -> None:
        target = resolve_integration_target(self._config, self._root)
        if target is None:
            return
        with _mutation_lease(self._target_checkout(target)) as lease_verdict:
            if lease_verdict != "acquired":
                self._defer_publication(_lease_failure(lease_verdict))
                return
            self._publication_held_since = None
            self._publication_starvation_warned = False
            from ralph.pipeline.auto_integrate_remote_sync import (
                reconcile_remote_publication,
            )

            if _git_operation_in_progress(self._root):
                logger.debug(
                    "auto_integrate catch-up publication {}", CATCHUP_DEFERRED_GIT_OPERATION
                )
                return
            window = self._publication_window(target)
            if window is None:
                logger.debug(
                    "auto_integrate catch-up publication deferred: {}",
                    CATCHUP_DEFERRED_AGENT_PHASE,
                )
                return
            with window:
                reconcile_remote_publication(
                    self._config,
                    self._root,
                    target,
                    remote=remote_target_name(self._config),
                    remote_client=self._remote_client,
                    rebase_stop_resolver=self._rebase_stop_resolver,
                )


def start_catchup_worker_if_enabled(
    config: UnifiedConfig,
    root: Path,
    *,
    interval_seconds: float = DEFAULT_CATCHUP_INTERVAL_SECONDS,
    remote_client: RemoteClient | None = None,
    rebase_stop_resolver: RebaseStopResolver | None = None,
) -> AutoIntegrateCatchupWorker | None:
    try:
        enabled_raw: object = object.__getattribute__(config.general, "auto_integrate_enabled")
    except AttributeError:
        enabled_raw = True
    if not (isinstance(enabled_raw, bool) and enabled_raw):
        return None
    worker = AutoIntegrateCatchupWorker(
        config,
        root,
        interval_seconds=interval_seconds,
        remote_client=remote_client,
        rebase_stop_resolver=rebase_stop_resolver,
    )
    threading.Thread(
        target=prune_expired_preservation_bundles,
        args=(Path(root) / ".agent",),
        name="ralph-preservation-prune",
        daemon=True,
    ).start()
    worker.start()
    return worker


__all__ = [
    "CATCHUP_DEFEDITELY_FAILED",
    "CATCHUP_DEFERRED_AGENT_PHASE",
    "CATCHUP_DEFERRED_GIT_OPERATION",
    "CATCHUP_DEFERRED_LOCAL_EDITS",
    "CATCHUP_DIRTY",
    "CATCHUP_DISABLED",
    "CATCHUP_DIVERGED",
    "CATCHUP_DIVERGED_NOTICE",
    "CATCHUP_FAST_FORWARDED",
    "CATCHUP_GIT_UNANSWERED",
    "CATCHUP_HEAD_UNREADABLE",
    "CATCHUP_IGNORED_FILE_WAITS",
    "CATCHUP_INDEX_BUSY",
    "CATCHUP_INDEX_NOT_SET",
    "CATCHUP_KILLED",
    "CATCHUP_LADDER_ESCALATED",
    "CATCHUP_LEASE_UNKNOWN",
    "CATCHUP_LEDGER_UNAVAILABLE",
    "CATCHUP_LOCK_CHANGED",
    "CATCHUP_LOCK_HELD",
    "CATCHUP_LOCK_TIMEOUT",
    "CATCHUP_LOCK_UNKNOWN",
    "CATCHUP_NOT_ON_BRANCH",
    "CATCHUP_NO_TARGET",
    "CATCHUP_ON_TARGET",
    "CATCHUP_REFUSED",
    "CATCHUP_REFUSED_AGENT_ACTIVE",
    "CATCHUP_REMOTE_SKIPPED",
    "CATCHUP_TARGET_UNREADABLE",
    "CATCHUP_TIMEOUT",
    "CATCHUP_UNKNOWN",
    "CATCHUP_UP_TO_DATE",
    "DEFAULT_CATCHUP_INTERVAL_SECONDS",
    "DEFAULT_CATCHUP_STALL_WINDOW_SECONDS",
    "AgentPhaseActivity",
    "AutoIntegrateCatchupWorker",
    "CatchupLedgerFailureBudget",
    "attempt_catchup_fast_forward",
    "catch_up_before_an_agent",
    "process_agent_phases",
    "resolve_integration_target",
    "settle_interrupted_catchup",
    "start_catchup_worker_if_enabled",
]
