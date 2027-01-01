from __future__ import annotations

import contextlib
import shutil
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.merge import WORKTREE_FOUND, WORKTREE_QUERY_FAILED, branch_sha, worktree_lookup
from ralph.git.operations import (
    _resolve_gitdir_paths,
    find_main_worktree_root,
    get_head_sha,
    is_repo_clean,
)
from ralph.git.rebase.rebase import (
    RebaseNoOp,
    RebaseSuccess,
    rebase_in_progress,
    rebase_onto,
)
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.pipeline._auto_integrate_reclaim import reclaim_dirty_target_worktree
from ralph.pipeline._target_reconciliation_handoff import finish_target_substep
from ralph.pipeline.auto_integrate_record import (
    MARK_RESOLVING_REBASE,
    IntegrationRecord,
    bind_integration_record_root,
    clear_record,
    read_record,
    write_record,
)
from ralph.pipeline.auto_integrate_transaction import integration_transaction
from ralph.pipeline.conflict_resolution.abort import abort_rebase_discarding_progress
from ralph.pipeline.conflict_resolution.rebase_loop import (
    RebaseStop,
    RebaseStopResolver,
    current_rebase_identity,
)
from ralph.pipeline.integration_resolution import retained_integration_reason
from ralph.pipeline.open_operation import held_by_an_operation
from ralph.pipeline.rebase_resolution_result import RebaseResolutionResult
from ralph.pipeline.resolution_outcome import (
    ConfigFailureOutcome,
    NextStrategyOutcome,
    ResolvedOutcome,
    RetryLaterOutcome,
    StopResolutionOutcome,
    UnknownOutcome,
    WaitingOutcome,
    assert_never,
)
from ralph.program_name import check_config_hint

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from ralph.config.models import UnifiedConfig
    from ralph.pipeline.conflict_resolution.session import ResolutionSession

CLEAN_ABORTED_RECONCILIATION_CONFLICT = "cleanly aborted conflict:"


@dataclass(frozen=True)
class ReconciliationOutcome:
    reconciled: bool
    reason: str
    cleanly_aborted: bool = False

    def __iter__(self) -> Iterator[bool | str]:
        yield self.reconciled
        yield self.reason


def reconcile_target_onto_remote(
    repo_root: Path,
    target: str,
    remote: str,
    *,
    rebase_stop_resolver: RebaseStopResolver | None = None,
    conflict_resolution_config: UnifiedConfig | None = None,
    reclaim_target_worktree: bool = True,
) -> ReconciliationOutcome:
    try:
        owner = _reconciliation_owner(repo_root, target)
    except GIT_CALL_FAILURES:
        return ReconciliationOutcome(
            reconciled=False,
            reason=f"target '{target}' is unavailable for reconciliation: git did not say where it "
            "is checked out; reconciliation will retry",
            cleanly_aborted=True,
        )
    if owner is not None:
        with integration_transaction(owner) as outcome:
            if not outcome.acquired or (
                owner != repo_root and retained_integration_reason(owner) is not None
            ):
                return ReconciliationOutcome(
                    reconciled=False,
                    reason=outcome.describe("target worktree busy; reconciliation will retry"),
                )
            held = held_by_an_operation(owner)
            if held:
                return ReconciliationOutcome(reconciled=False, reason=held, cleanly_aborted=True)
            checked_owner, pre_target_sha, reason = _reconciliation_preconditions(
                repo_root,
                target,
                remote,
                reclaim_target_worktree=reclaim_target_worktree,
                expected_owner=owner,
            )
            if reason is not None or checked_owner != owner or pre_target_sha is None:
                return ReconciliationOutcome(
                    reconciled=False,
                    reason=reason or f"target '{target}' changed owner before reconciliation",
                )
            return _reconcile_owned_target(
                repo_root,
                owner,
                target,
                remote,
                pre_target_sha,
                branch_sha(owner, f"refs/remotes/{remote}/{target}"),
                rebase_stop_resolver,
                conflict_resolution_config,
            )

    return _reconcile_unowned_target(
        repo_root,
        target,
        remote,
        rebase_stop_resolver=rebase_stop_resolver,
        conflict_resolution_config=conflict_resolution_config,
    )


def _reconcile_owned_target(
    repo_root: Path,
    owner: Path,
    target: str,
    remote: str,
    pre_target_sha: str,
    remote_sha: str | None,
    rebase_stop_resolver: RebaseStopResolver | None,
    conflict_resolution_config: UnifiedConfig | None,
    *,
    is_temporary: bool = False,
) -> ReconciliationOutcome:
    if remote_sha is None:
        return ReconciliationOutcome(
            reconciled=False,
            reason=f"target '{target}' is unavailable for reconciliation: missing {remote}/{target}",
        )
    record = IntegrationRecord(
        phase="integrating",
        target=target,
        pre_feature_sha=pre_target_sha,
        pre_target_sha=remote_sha,
        operation_kind="target_reconcile",
        owning_worktree=str(owner),
        initiating_feature_sha=get_head_sha(repo_root)
        if owner.resolve() != repo_root.resolve()
        else None,
    )
    try:
        write_record(repo_root, record)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        return ReconciliationOutcome(
            reconciled=False,
            reason=f"reconciliation of {target} deferred: recovery record unavailable: {exc}",
        )
    try:
        finished = _rebase_owned_target(
            repo_root,
            owner,
            remote_sha,
            target,
            remote,
            record,
            rebase_stop_resolver,
            conflict_resolution_config,
            is_temporary=is_temporary,
        )
        detail = "conflicted"
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        finished = None if is_temporary else _rebase_not_known_as_own(repo_root, owner, record)
        detail = str(exc)
    if finished is not None:
        return finished
    return _abort_restore_or_retain_record(
        repo_root, owner, target, remote, pre_target_sha, detail, is_temporary=is_temporary
    )


def _rebase_owned_target(
    repo_root: Path,
    owner: Path,
    remote_sha: str,
    target: str,
    remote: str,
    record: IntegrationRecord,
    rebase_stop_resolver: RebaseStopResolver | None,
    conflict_resolution_config: UnifiedConfig | None,
    *,
    is_temporary: bool,
) -> ReconciliationOutcome | None:
    held = held_by_an_operation(owner)
    if held:
        clear_record(repo_root)
        return ReconciliationOutcome(reconciled=False, reason=held, cleanly_aborted=True)
    outcome = rebase_onto(remote_sha, repo_root=owner)
    if isinstance(outcome, (RebaseSuccess, RebaseNoOp)) and not rebase_in_progress(owner):
        return _clear_successful_reconciliation_record(repo_root, target, remote)
    if not rebase_in_progress(owner):
        return None
    if not is_temporary:
        not_own = _unless_own(repo_root, owner, record)
        if not_own is not None:
            return not_own
    if rebase_stop_resolver is not None:
        return _resolve_owned_reconciliation(
            repo_root,
            owner,
            target,
            remote,
            record,
            rebase_stop_resolver,
            conflict_resolution_config,
            is_temporary=is_temporary,
        )
    if rebase_in_progress(owner):
        abort_rebase_discarding_progress(owner)
    return None


def _rebase_not_known_as_own(
    repo_root: Path, owner: Path, record: IntegrationRecord
) -> ReconciliationOutcome | None:
    try:
        return _unless_own(repo_root, owner, record) if rebase_in_progress(owner) else None
    except GIT_CALL_FAILURES:
        return _owner_of_rebase_unknown(owner, record)


def _unless_own(
    repo_root: Path, owner: Path, record: IntegrationRecord
) -> ReconciliationOutcome | None:
    found = current_rebase_identity(owner)
    if found == (record.pre_feature_sha, record.pre_target_sha):
        return None
    if None in found:
        return _owner_of_rebase_unknown(owner, record)
    clear_record(repo_root)
    return ReconciliationOutcome(
        reconciled=False,
        reason=held_by_an_operation(owner)
        or "another rebase in the target's checkout has just ended; reconciliation will retry",
        cleanly_aborted=True,
    )


def _owner_of_rebase_unknown(owner: Path, record: IntegrationRecord) -> ReconciliationOutcome:
    return ReconciliationOutcome(
        reconciled=False,
        reason=f"reconciliation of {record.target} retained for recovery: git did not say whose "
        f"rebase is open in {owner}",
    )


def _resolve_owned_reconciliation(
    repo_root: Path,
    owner: Path,
    target: str,
    remote: str,
    record: IntegrationRecord,
    resolver: RebaseStopResolver,
    conflict_resolution_config: UnifiedConfig | None,
    *,
    is_temporary: bool = False,
) -> ReconciliationOutcome:
    _original, onto = current_rebase_identity(owner)
    write_record(
        repo_root,
        record.with_transition(
            MARK_RESOLVING_REBASE,
            resolving_rebase=True,
            pre_target_sha=onto,
        ),
    )
    detail = "resolution interrupted"
    try:
        with bind_integration_record_root(owner, repo_root):
            outcome = _resolve_rebase_stop(
                owner,
                f"{remote}/{target}",
                resolver,
                conflict_resolution_config,
                record,
            )
        match outcome:
            case ResolvedOutcome():
                if not rebase_in_progress(owner):
                    return _clear_successful_reconciliation_record(repo_root, target, remote)
            case WaitingOutcome(external_condition=condition, resumes_when=resumes_when):
                detail = f"waiting for {condition}; resumes when {resumes_when}"
            case RetryLaterOutcome(until=until, on_change=on_change):
                detail = on_change or f"retry after {until}"
            case NextStrategyOutcome(strategy=strategy):
                detail = f"continuing with autonomous strategy: {strategy}"
            case ConfigFailureOutcome(file=file):
                detail = check_config_hint(file)
            case UnknownOutcome(error=error):
                detail = f"unknown reconciliation outcome: {error}"
            case _ as unreachable:
                assert_never(unreachable)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        detail = f"resolution interrupted: {exc}"
    if is_temporary:
        with suppress(OSError, RuntimeError, ValueError):
            if rebase_in_progress(owner):
                abort_rebase_discarding_progress(owner)
            clear_record(repo_root)
        return ReconciliationOutcome(
            reconciled=False,
            reason=f"reconciliation of {target} with {remote}/{target} "
            f"{CLEAN_ABORTED_RECONCILIATION_CONFLICT} {detail}",
            cleanly_aborted=True,
        )
    current = read_record(repo_root)
    if current is not None and current.resolution_gate_key is not None:
        write_record(repo_root, current.with_resolution_gate_key(None))
    return ReconciliationOutcome(
        reconciled=False,
        reason=f"reconciliation of {target} with {remote}/{target} retained for recovery: {detail}",
    )


def resolve_rebase_in_progress(
    owner: Path,
    target: str,
    resolver: RebaseStopResolver,
    *,
    session: ResolutionSession | None = None,
) -> StopResolutionOutcome:
    from ralph.config.models import UnifiedConfig
    from ralph.pipeline._stop_resolution_entry import production_rebase_runner
    from ralph.pipeline.conflict_resolution.rebase_loop import (
        resolution_session_from_config,
    )

    runner = production_rebase_runner()
    resolved_session = (
        session if session is not None else resolution_session_from_config(UnifiedConfig())
    )
    if runner.resolve_rebase(owner, target, resolver, session=resolved_session):
        return ResolvedOutcome()
    return RetryLaterOutcome(on_change="rebase resolution state changes")


_DEFAULT_RESOLVE_REBASE_IN_PROGRESS = resolve_rebase_in_progress


def _coerce_stop_resolution_outcome(raw_res: object) -> StopResolutionOutcome:
    if isinstance(
        raw_res,
        (
            ResolvedOutcome,
            WaitingOutcome,
            RetryLaterOutcome,
            NextStrategyOutcome,
            ConfigFailureOutcome,
            UnknownOutcome,
        ),
    ):
        return raw_res
    if isinstance(raw_res, bool):
        return (
            ResolvedOutcome()
            if raw_res
            else RetryLaterOutcome(on_change="rebase resolution declined")
        )
    if raw_res:
        return ResolvedOutcome()
    return RetryLaterOutcome(on_change="rebase resolution state changes")


def _resolve_overridden_rebase(
    owner: Path,
    target: str,
    resolver: RebaseStopResolver,
    config: UnifiedConfig | None,
) -> StopResolutionOutcome:
    from ralph.pipeline.conflict_resolution.rebase_loop import (
        resolution_session_from_config,
    )

    session = resolution_session_from_config(config) if config is not None else None
    try:
        raw_outcome = resolve_rebase_in_progress(owner, target, resolver, session=session)
    except TypeError:
        raw_outcome = resolve_rebase_in_progress(owner, target, resolver)
    return _coerce_stop_resolution_outcome(raw_outcome)


def _is_absent_stop_resolver(
    resolver: object,
) -> TypeGuard[Callable[[Path, str, RebaseStop | None], bool | StopResolutionOutcome]]:
    return callable(resolver)


def _resolve_with_absent_stop(
    resolver: object,
    owner: Path,
    target: str,
) -> bool | StopResolutionOutcome:
    if _is_absent_stop_resolver(resolver):
        return resolver(owner, target, None)
    raise TypeError("rebase stop resolver must be callable")


def _resolve_rebase_stop(
    owner: Path,
    target: str,
    resolver: RebaseStopResolver,
    config: UnifiedConfig | None,
    record: IntegrationRecord,
) -> StopResolutionOutcome:
    if not owner.exists() or not (owner / ".git").exists():
        return _coerce_stop_resolution_outcome(_resolve_with_absent_stop(resolver, owner, target))
    if resolve_rebase_in_progress is not _DEFAULT_RESOLVE_REBASE_IN_PROGRESS:
        return _resolve_overridden_rebase(owner, target, resolver, config)
    from ralph.pipeline._stop_resolution_entry import attempt_stop_resolution
    from ralph.pipeline.effect_executor import current_agent_effect_dependencies
    from ralph.pipeline.stop_resolution_blocked import StopResolutionBlocked
    from ralph.pipeline.stop_resolution_trigger import StopResolutionTrigger

    controller = current_agent_effect_dependencies().recovery_controller
    attempt_result = attempt_stop_resolution(
        None,
        StopResolutionTrigger(
            name="rebase_stop",
            root=owner,
            target=target,
            resolver=resolver,
            record=read_record(owner) or record,
            conflict_config=None if config is None else config.conflict_resolution,
            recovery_controller=controller,
            eligible_agents=() if controller is None else None,
        ),
    )
    if isinstance(attempt_result, StopResolutionBlocked):
        return WaitingOutcome(attempt_result.reason, "resolution attempt key changes")
    if isinstance(attempt_result, RebaseResolutionResult):
        return attempt_result.outcome
    return _coerce_stop_resolution_outcome(attempt_result)


def _clear_successful_reconciliation_record(
    repo_root: Path, target: str, remote: str
) -> ReconciliationOutcome:
    try:
        retained = read_record(repo_root)
        if retained is not None:
            finish_target_substep(repo_root, retained)
        else:
            clear_record(repo_root)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        return ReconciliationOutcome(
            reconciled=False,
            reason=f"reconciliation of {target} with {remote}/{target} retained for recovery: "
            f"record cleanup failed: {exc}",
        )
    return ReconciliationOutcome(reconciled=True, reason="")


_TEMP_WORKTREE_PREFIX = "ralph-reconcile-"
_TEMP_WORKTREE_MARK = "ralph-temporary-checkout"


def _is_temporary_reconciliation_worktree(path: Path) -> bool:
    try:
        gitdir, _commondir = _resolve_gitdir_paths(path)
        return gitdir is not None and (gitdir / _TEMP_WORKTREE_MARK).is_file()
    except (OSError, ValueError):
        return False


def _mark_as_temporary(path: Path) -> None:
    with contextlib.suppress(OSError, ValueError):
        gitdir, _commondir = _resolve_gitdir_paths(path)
        if gitdir is not None:
            write_text_if_changed(DEFAULT_FILE_BACKEND, gitdir / _TEMP_WORKTREE_MARK, "")


def _cleanup_temporary_worktree(
    primary_root: Path,
    temp_dir: Path,
    repo_root: Path,
    pre_target_sha: str | None = None,
) -> None:
    with contextlib.suppress(Exception):
        if rebase_in_progress(temp_dir):
            abort_rebase_discarding_progress(temp_dir)

    with contextlib.suppress(Exception):
        run_git(
            ("worktree", "remove", "--force", str(temp_dir)),
            cwd=primary_root,
            label="reconciliation:remove-temp-worktree",
        )

    if temp_dir.exists():
        shutil.rmtree(temp_dir, ignore_errors=True)

    with contextlib.suppress(Exception):
        run_git(
            ("worktree", "prune"),
            cwd=primary_root,
            label="reconciliation:prune-temp-worktree",
        )

    with contextlib.suppress(Exception):
        retained = read_record(repo_root)
        if retained is not None and retained.owning_worktree == str(temp_dir):
            clear_record(repo_root)


def _reconciliation_owner(repo_root: Path, target: str) -> Path | None:
    primary_root = find_main_worktree_root(repo_root)
    verdict, owner = worktree_lookup(primary_root, target)
    if verdict == WORKTREE_QUERY_FAILED:
        raise RuntimeError(f"git worktree list did not answer for '{target}'")
    if verdict != WORKTREE_FOUND or owner is None:
        return None

    if _is_temporary_reconciliation_worktree(owner):
        with integration_transaction(owner) as outcome:
            if not outcome.acquired:
                return owner
            _cleanup_temporary_worktree(primary_root, owner, repo_root)
            with contextlib.suppress(Exception):
                verdict, owner = worktree_lookup(primary_root, target)
                if verdict == WORKTREE_FOUND and owner is not None:
                    return owner
            return None

    return owner


def _unowned_target_preconditions(
    primary_root: Path, target: str, remote: str
) -> tuple[str | None, str | None, str | None]:
    remote_ref = f"{remote}/{target}"
    try:
        pre_sha = branch_sha(primary_root, target)
        remote_sha = branch_sha(primary_root, remote_ref)
    except (OSError, RuntimeError, ValueError, KeyError):
        return None, None, f"target '{target}' is unavailable for reconciliation"
    if pre_sha is None:
        return None, None, f"target '{target}' is unavailable for reconciliation"
    if remote_sha is None:
        return (
            None,
            None,
            f"target '{target}' is unavailable for reconciliation: missing {remote_ref}",
        )
    return pre_sha, remote_sha, None


def _reconcile_in_temporary_workspace(
    *,
    repo_root: Path,
    primary_root: Path,
    target: str,
    remote: str,
    pre_target_sha: str,
    remote_sha: str,
    rebase_stop_resolver: RebaseStopResolver | None,
    conflict_resolution_config: UnifiedConfig | None,
) -> ReconciliationOutcome:
    safe_target = target.replace("/", "_")
    temp_dir = Path(tempfile.mkdtemp(prefix=f"{_TEMP_WORKTREE_PREFIX}{safe_target}-"))

    add_res = run_git(
        ("worktree", "add", str(temp_dir), target),
        cwd=primary_root,
        label="reconciliation:add-temp-worktree",
    )
    if add_res.returncode != 0:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        with contextlib.suppress(Exception):
            run_git(
                ("worktree", "prune"),
                cwd=primary_root,
                label="reconciliation:prune-failed-temp-worktree",
            )
        return ReconciliationOutcome(
            reconciled=False,
            reason=f"target '{target}' could not allocate reconciliation workspace: "
            f"{add_res.stderr.strip() or add_res.stdout.strip()}",
        )

    _mark_as_temporary(temp_dir)
    try:
        with integration_transaction(temp_dir) as outcome:
            if not outcome.acquired:
                return ReconciliationOutcome(
                    reconciled=False,
                    reason=outcome.describe("target worktree busy; reconciliation will retry"),
                )

            wt_target_sha = branch_sha(temp_dir, target)
            if wt_target_sha is None or wt_target_sha != pre_target_sha:
                return ReconciliationOutcome(
                    reconciled=False, reason=f"target '{target}' changed before reconciliation"
                )

            return _reconcile_owned_target(
                repo_root,
                temp_dir,
                target,
                remote,
                pre_target_sha,
                remote_sha,
                rebase_stop_resolver,
                conflict_resolution_config,
                is_temporary=True,
            )
    finally:
        _cleanup_temporary_worktree(primary_root, temp_dir, repo_root, pre_target_sha)


def _reconcile_unowned_target(
    repo_root: Path,
    target: str,
    remote: str,
    *,
    rebase_stop_resolver: RebaseStopResolver | None = None,
    conflict_resolution_config: UnifiedConfig | None = None,
) -> ReconciliationOutcome:
    try:
        primary_root = find_main_worktree_root(repo_root)
    except (OSError, RuntimeError, ValueError, KeyError):
        return ReconciliationOutcome(
            reconciled=False, reason=f"target '{target}' is unavailable for reconciliation"
        )

    pre_target_sha, remote_target_sha, reason = _unowned_target_preconditions(
        primary_root, target, remote
    )
    if reason is not None or pre_target_sha is None or remote_target_sha is None:
        return ReconciliationOutcome(
            reconciled=False,
            reason=reason or f"target '{target}' is unavailable for reconciliation",
        )

    if pre_target_sha == remote_target_sha:
        return ReconciliationOutcome(reconciled=True, reason="")

    return _reconcile_in_temporary_workspace(
        repo_root=repo_root,
        primary_root=primary_root,
        target=target,
        remote=remote,
        pre_target_sha=pre_target_sha,
        remote_sha=remote_target_sha,
        rebase_stop_resolver=rebase_stop_resolver,
        conflict_resolution_config=conflict_resolution_config,
    )


def _reconciliation_preconditions(
    repo_root: Path,
    target: str,
    remote: str,
    *,
    reclaim_target_worktree: bool,
    expected_owner: Path,
) -> tuple[Path | None, str | None, str | None]:
    try:
        verdict, owner = worktree_lookup(find_main_worktree_root(repo_root), target)
        if verdict != WORKTREE_FOUND or owner is None:
            return None, None, f"target '{target}' has no owning worktree for reconciliation"
        if owner != expected_owner:
            return None, None, f"target '{target}' changed owner before reconciliation"
        if not is_repo_clean(owner) and (
            not reclaim_target_worktree or reclaim_dirty_target_worktree(owner, target) is None
        ):
            return (
                None,
                None,
                f"target worktree is dirty; skipped reconciliation of {remote}/{target}",
            )
        pre_target_sha = branch_sha(owner, target)
    except (OSError, RuntimeError, ValueError, KeyError):
        return None, None, f"target '{target}' is unavailable for reconciliation"
    if pre_target_sha is None:
        return None, None, f"target '{target}' disappeared before reconciliation"
    return owner, pre_target_sha, None


def _abort_restore_or_retain_record(
    repo_root: Path,
    owner: Path,
    target: str,
    remote: str,
    pre_target_sha: str,
    detail: str,
    *,
    is_temporary: bool = False,
) -> ReconciliationOutcome:
    try:
        if rebase_in_progress(owner):
            abort_rebase_discarding_progress(owner)
        if rebase_in_progress(owner) and not is_temporary:
            return ReconciliationOutcome(
                reconciled=False,
                reason=f"reconciliation of {target} with {remote}/{target} retained for recovery: {detail}",
            )
        if branch_sha(owner, target) != pre_target_sha:
            if not is_temporary:
                return ReconciliationOutcome(
                    reconciled=False,
                    reason=f"reconciliation of {target} with {remote}/{target} retained for recovery: {detail}; "
                    "target moved during reconciliation",
                )
            with contextlib.suppress(Exception):
                run_git(
                    ("update-ref", f"refs/heads/{target}", pre_target_sha),
                    cwd=owner,
                    label="reconciliation:restore-target",
                )
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        if not is_temporary:
            return ReconciliationOutcome(
                reconciled=False,
                reason=f"reconciliation of {target} with {remote}/{target} retained for recovery: {detail}; "
                f"restore failed: {exc}",
            )
    try:
        retained = read_record(repo_root)
        if retained is not None:
            finish_target_substep(repo_root, retained)
        else:
            clear_record(repo_root)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        if not is_temporary:
            return ReconciliationOutcome(
                reconciled=False,
                reason=f"reconciliation of {target} with {remote}/{target} retained for recovery: {detail}; "
                f"record cleanup failed: {exc}",
            )
    return ReconciliationOutcome(
        reconciled=False,
        reason=f"reconciliation of {target} with {remote}/{target} "
        f"{CLEAN_ABORTED_RECONCILIATION_CONFLICT} {detail}",
        cleanly_aborted=True,
    )


__all__ = [
    "CLEAN_ABORTED_RECONCILIATION_CONFLICT",
    "ReconciliationOutcome",
    "reconcile_target_onto_remote",
]
