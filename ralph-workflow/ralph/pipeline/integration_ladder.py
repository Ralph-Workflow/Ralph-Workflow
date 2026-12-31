from __future__ import annotations

import hashlib
import json
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.config.general_config import LAST_RESORT_WAIT_SECONDS
from ralph.git._own_repository import folder_with_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed, write_text_if_changed
from ralph.pipeline._auto_integrate_config import configured_last_resort_wait_seconds
from ralph.pipeline._integration_ladder_evidence import (
    _LADDER_ACTION_VALUES,
    _RUNG_ACTION_VALUE,
    BACKOFF_BASE_SECONDS,
    BACKOFF_CAP_SECONDS,
    _is_terminal,
    _record_evidence,
    _rung_attempt_satisfied,
    _rung_key,
)
from ralph.pipeline._integration_ladder_seams import (
    EnvironmentFailure,
    EnvironmentProbe,
    FileQuarantine,
    GitPlumbing,
    LadderOutcome,
    LandResult,
    RepointResult,
    RungPostCondition,
)
from ralph.pipeline.integration_actions import Clock, current_clock
from ralph.pipeline.integration_decision import (
    CLEANUP_LADDER_ORDER,
    CleanupLadderRung,
)
from ralph.pipeline.integration_observation import InProgressKind
from ralph.pipeline.integration_preservation_bundle import (
    carry_preserved_commits,
    preserve_integration_state,
    reapply_preserved_progress,
)
from ralph.pipeline.ladder_effect import LadderEffect
from ralph.pipeline.ladder_effect_kind import LadderEffectKind
from ralph.pipeline.ladder_facts import LadderFacts
from ralph.pipeline.ladder_state import LadderState
from ralph.pipeline.ladder_step_result import LadderStepResult
from ralph.pipeline.ladder_transition import LadderTransition
from ralph.pipeline.landed_verdict import LandedVerdict, expected_landed_facts, landed_status
from ralph.pipeline.last_resort_agent_pool import LastResortAgentPool
from ralph.pipeline.last_resort_agent_proof import LastResortAgentProof
from ralph.pipeline.last_resort_wait_proof import LastResortWaitProof

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.pipeline.auto_integrate_record import IntegrationRecord
    from ralph.pipeline.integration_attempt_ledger import (
        AttemptLedger,
        AttemptLedgerState,
    )
    from ralph.pipeline.integration_preservation_bundle import IntegrationPreservationBundle
    from ralph.recovery.agent_failure_ledger import AgentFailureLedger

__all__ = [
    "LADDER_ATTEMPT_BUDGET",
    "LAST_RESORT_DEFECT_LOG_FILENAME",
    "LAST_RESORT_DISABLED_NO_SIGNATURE",
    "LAST_RESORT_PRECONDITIONS",
    "LAST_RESORT_REFUSED_NO_PRESERVED_COPY",
    "LAST_RESORT_TERMINAL_NO_SIGNATURE",
    "LAST_RESORT_WAIT_SECONDS",
    "PRESERVED_COPY_LEDGER_KEY",
    "QUARANTINE_COPY_LEDGER_KEY",
    "EnvironmentFailure",
    "EnvironmentProbe",
    "FileQuarantine",
    "GitPlumbing",
    "LadderEffect",
    "LadderEffectKind",
    "LadderFacts",
    "LadderOutcome",
    "LadderState",
    "LadderStepResult",
    "LadderTransition",
    "LandResult",
    "LandedVerdict",
    "RepointResult",
    "RungPostCondition",
    "adapt_environment_and_retry",
    "configured_last_resort_wait_seconds",
    "decide_ladder_transition",
    "ensure_preserved_copy",
    "evaluate_last_resort_preconditions",
    "ladder_charge_count",
    "ladder_facts_fingerprint",
    "last_resort_recovery",
    "last_resort_wait_proof",
    "preserve_via_temp_index",
    "preserved_copy_identity",
    "quarantine_and_restore",
    "reap_worktree_stale_locks",
    "rebuild_in_fresh_worktree",
    "record_salvage_attempt",
    "resume_rung",
    "run_ladder_rung",
    "terminal_completion_message",
]


LADDER_ATTEMPT_BUDGET: Final[int] = 16


_LastResortAgentPool = LastResortAgentPool
_LastResortAgentProof = LastResortAgentProof
_LastResortWaitProof = LastResortWaitProof
LAST_RESORT_PRECONDITIONS: Final[tuple[str, ...]] = (
    "rungs_1_to_5_tried_or_shown_impossible",
    "salvage_resolver_agent_tried",
    "salvage_rebase_first_ladder_retried",
    "salvage_fresh_worktree_rebuild_tried",
    "ladder_attempt_budget_spent",
    "fresh_reobservation_confirms_blocking_state",
)

LAST_RESORT_TERMINAL_NO_SIGNATURE: Final[str] = "terminal:disabled:no-blocking-signature"

LAST_RESORT_DISABLED_NO_SIGNATURE: Final[str] = "failed:disabled:no-blocking-signature"

LAST_RESORT_REFUSED_NO_PRESERVED_COPY: Final[str] = "terminal:refused:no-preserved-copy"

NO_ENABLED_NEXT_RUNG: Final[str] = "terminal:no-enabled-next-rung"

type ResolutionAttemptKey = tuple[str | None, tuple[str, ...], str | None]

PRESERVED_COPY_LEDGER_KEY: Final[str] = "preserved:alternate_preservation"

QUARANTINE_COPY_LEDGER_KEY: Final[str] = "preserved:quarantine"

SALVAGE_KINDS: Final[tuple[str, ...]] = (
    "resolver_agent",
    "rebase_first_retry",
    "fresh_worktree_rebuild",
)

LAST_RESORT_DEFECT_LOG_FILENAME: Final[str] = "last-resort-defects.jsonl"

_FAILED_STRATEGY_PREFIXES: Final[tuple[str, ...]] = ("failed:", "impossible:")

_RESET_CAPABLE_RUNGS: Final[frozenset[CleanupLadderRung]] = frozenset(
    {
        CleanupLadderRung.QUARANTINE,
        CleanupLadderRung.FRESH_WORKTREE,
        CleanupLadderRung.LAST_RESORT,
    }
)


_RUNG_STATES: Final[dict[CleanupLadderRung, LadderState]] = {
    CleanupLadderRung.NORMAL_CLEANUP: LadderState.NORMAL_CLEANUP,
    CleanupLadderRung.ALTERNATE_PRESERVATION: LadderState.ALTERNATE_PRESERVATION,
    CleanupLadderRung.QUARANTINE: LadderState.QUARANTINE,
    CleanupLadderRung.FRESH_WORKTREE: LadderState.FRESH_WORKTREE,
    CleanupLadderRung.ENVIRONMENT_DEGRADE: LadderState.ENVIRONMENT_DEGRADE,
    CleanupLadderRung.LAST_RESORT: LadderState.LAST_RESORT,
}


_RUNG_POST_CONDITIONS: Final[dict[CleanupLadderRung, RungPostCondition]] = {
    CleanupLadderRung.NORMAL_CLEANUP: RungPostCondition.STOP_GONE,
    CleanupLadderRung.ALTERNATE_PRESERVATION: RungPostCondition.BLOCKING_OBSERVATION_CHANGED,
    CleanupLadderRung.QUARANTINE: RungPostCondition.BLOCKING_OBSERVATION_CHANGED,
    CleanupLadderRung.FRESH_WORKTREE: RungPostCondition.BRANCH_LANDED,
    CleanupLadderRung.ENVIRONMENT_DEGRADE: RungPostCondition.BLOCKING_OBSERVATION_CHANGED,
    CleanupLadderRung.LAST_RESORT: RungPostCondition.TIP_MOVED,
}


def _next_enabled_rung(
    current: CleanupLadderRung,
    enabled_rungs: frozenset[CleanupLadderRung],
) -> CleanupLadderRung | None:
    index = CLEANUP_LADDER_ORDER.index(current)
    return next((rung for rung in CLEANUP_LADDER_ORDER[index + 1 :] if rung in enabled_rungs), None)


def decide_ladder_transition(facts: LadderFacts) -> LadderTransition:
    _ = facts.clock_now
    if facts.landed is LandedVerdict.LANDED:
        transition = LadderTransition(
            LadderState.LANDED, terminal=False, reason="landed", next_rung=None, effects=()
        )
    elif facts.terminal_for_attempt:
        transition = LadderTransition(
            LadderState.COMPLETE_IN_PLACE,
            terminal=True,
            reason=facts.reason,
            next_rung=None,
            effects=(),
        )
    elif facts.rung is None:
        transition = _completion_in_place_transition(NO_ENABLED_NEXT_RUNG)
    elif facts.outcome is None:
        transition = LadderTransition(
            _RUNG_STATES[facts.rung],
            terminal=False,
            reason=facts.reason,
            next_rung=facts.rung,
            effects=(LadderEffect(LadderEffectKind.RUN_RUNG, facts.rung),),
        )
    else:
        next_rung = _next_enabled_rung(facts.rung, facts.enabled_rungs)
        terminal = facts.outcome == "terminal" or (
            facts.reason.startswith("failed:disabled:") and next_rung is None
        )
        if terminal:
            transition = _completion_in_place_transition(facts.reason)
        elif facts.outcome == "waiting" or facts.reason.startswith("autonomous-transition:"):
            transition = LadderTransition(
                _RUNG_STATES[facts.rung],
                terminal=False,
                reason=facts.reason,
                next_rung=facts.rung,
                effects=(),
            )
        elif next_rung is None:
            transition = _completion_in_place_transition(NO_ENABLED_NEXT_RUNG)
        else:
            transition = LadderTransition(
                _RUNG_STATES[next_rung],
                terminal=False,
                reason=facts.reason,
                next_rung=next_rung,
                effects=(LadderEffect(LadderEffectKind.EMIT_ESCALATION, next_rung),),
            )
    return transition


def _completion_in_place_transition(reason: str) -> LadderTransition:
    effects = (
        LadderEffect(LadderEffectKind.EMIT_TERMINAL),
        LadderEffect(LadderEffectKind.RECORD_TERMINAL_MARKER),
    )
    return LadderTransition(
        LadderState.COMPLETE_IN_PLACE, terminal=True, reason=reason, next_rung=None, effects=effects
    )


def ladder_facts_fingerprint(
    record: IntegrationRecord,
    *,
    observed_head: str | None,
    target_tip: str | None,
) -> str:
    attempt_key = record.resolution_gate_key
    attempt = (
        "unset"
        if attempt_key is None
        else ",".join(
            (
                attempt_key[0] or "unset",
                ";".join(attempt_key[1]) or "no-agents",
                attempt_key[2] or "unset",
            )
        )
    )
    return "|".join(
        (
            observed_head or "unreadable",
            target_tip or "unreadable",
            record.integrated_feature_sha or "unset",
            record.pre_target_sha or "unset",
            record.pre_feature_sha or "unset",
            record.rebase_continue_stop or "unset",
            record.rebase_continue_head or "unset",
            record.rebase_continue_tree or "unset",
            record.merge_commit_parent or "unset",
            attempt,
        )
    )


def ladder_charge_count(state: AttemptLedgerState) -> int:
    total = state.saturated_repeats
    for (_signature, action), count in state.repeat_counts.items():
        if action in _LADDER_ACTION_VALUES:
            total += count
    return total


def record_salvage_attempt(ledger: AttemptLedger, kind: str, outcome: str) -> None:
    if kind not in SALVAGE_KINDS:
        raise ValueError(f"unknown salvage kind: {kind!r}")
    _record_evidence(ledger, f"salvage:{kind}", outcome)


def resume_rung(state: AttemptLedgerState) -> CleanupLadderRung | None:
    for rung in CLEANUP_LADDER_ORDER:
        value = state.ladder_evidence.get(_rung_key(rung))
        if value is None or value == "intent":
            return rung
    return None


def evaluate_last_resort_preconditions(
    state: AttemptLedgerState,
    *,
    decided_signature: str,
    fresh_signature: str,
    budget: int = LADDER_ATTEMPT_BUDGET,
) -> dict[str, str]:
    evidence = state.ladder_evidence
    results: dict[str, str] = {}

    rung_report: list[str] = []
    rungs_met = True
    for rung in CLEANUP_LADDER_ORDER[:-1]:
        value = evidence.get(_rung_key(rung))
        rung_report.append(f"{_RUNG_ACTION_VALUE[rung]}={value or 'never-tried'}")
        if not _rung_attempt_satisfied(value):
            rungs_met = False
    results[LAST_RESORT_PRECONDITIONS[0]] = (
        f"met: rungs 1-5 each terminal ({'; '.join(rung_report)})"
        if rungs_met
        else f"unmet: {'; '.join(rung_report)}"
    )

    for kind, name in (
        ("resolver_agent", LAST_RESORT_PRECONDITIONS[1]),
        ("rebase_first_retry", LAST_RESORT_PRECONDITIONS[2]),
        ("fresh_worktree_rebuild", LAST_RESORT_PRECONDITIONS[3]),
    ):
        value = evidence.get(f"salvage:{kind}")
        results[name] = (
            f"met: salvage:{kind}={value}"
            if _is_terminal(value)
            else f"unmet: salvage:{kind}={value or 'never-tried'}"
        )

    charges = ladder_charge_count(state)
    results[LAST_RESORT_PRECONDITIONS[4]] = (
        f"met: {charges} charges >= budget {budget}"
        if charges >= budget
        else f"unmet: {charges} charges < budget {budget}"
    )

    reconfirmed = bool(decided_signature) and fresh_signature == decided_signature
    results[LAST_RESORT_PRECONDITIONS[5]] = (
        "met: re-observation within the current tick matches the blocking signature"
        if reconfirmed
        else f"unmet: fresh signature {fresh_signature!r} != blocking {decided_signature!r}"
    )
    return results


def preserve_via_temp_index(
    root: Path,
    *,
    git: GitPlumbing,
    fs: FileQuarantine,
    ledger: AttemptLedger,
    state_dir: Path,
    owning_worktree: str | None = None,
    is_landed: Callable[[str], bool] | None = None,
) -> LadderStepResult:
    rung = CleanupLadderRung.ALTERNATE_PRESERVATION
    key = _rung_key(rung)
    _record_evidence(ledger, key, "intent")
    paths = git.changed_paths(root)
    if paths is None:
        value = "failed:changed-paths-unreadable"
        _record_evidence(ledger, key, value)
        return LadderStepResult(rung, "failed", value, evidence={key: value})
    if not paths:
        value = "succeeded:nothing-to-preserve"
        _record_evidence(ledger, key, value)
        return LadderStepResult(rung, "succeeded", value, evidence={key: value})
    head = git.head_sha(root)
    if head is not None:
        ref = git.commit_dirt(root, head, owning_worktree)
        if ref is not None and git.ref_is_readable(root, ref):
            value = f"succeeded:ref={ref}"
            _record_evidence(ledger, key, value)
            _record_evidence(ledger, "preserved:alternate_preservation", ref)
            logger.info("integration ladder rung 2: dirt preserved at {}", ref)
            return LadderStepResult(
                rung, "succeeded", value, preserved_ref=ref, evidence={key: value}
            )

    pruned = fs.prune_regenerable_artifacts(state_dir)
    pruned_refs: tuple[str, ...] = ()
    if is_landed is not None:
        pruned_refs = git.prune_landed_backup_refs(root, is_landed)
    logger.info(
        "integration ladder rung 2: ref route failed; freed {} artifacts and "
        "{} verified-landed backup refs before writing the sidecar",
        len(pruned),
        len(pruned_refs),
    )
    preserved_dir = state_dir / "preserved"
    preserved_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256("\0".join(paths).encode(errors="surrogateescape")).hexdigest()
    token = f"{digest[:12]}-{head[:8] if head else 'nohead'}"
    patch_path = preserved_dir / f"{token}.patch"
    tar_path = preserved_dir / f"{token}.tar"
    patch_ok = git.write_patch(root, paths, patch_path)
    tar_ok = git.archive_paths(root, paths, tar_path)
    verified = (
        patch_ok and tar_ok and fs.path_is_readable(patch_path) and fs.path_is_readable(tar_path)
    )
    if verified:
        value = f"succeeded:sidecar={patch_path}"
        _record_evidence(ledger, key, value)
        _record_evidence(ledger, "preserved:alternate_preservation", str(patch_path))
        return LadderStepResult(
            rung, "succeeded", value, preserved_sidecar=str(patch_path), evidence={key: value}
        )
    value = "failed:no-durable-copy"
    _record_evidence(ledger, key, value)
    return LadderStepResult(rung, "failed", value, evidence={key: value})


def _put_changes_back(
    root: Path, bundle: IntegrationPreservationBundle, ledger: AttemptLedger
) -> bool:
    if reapply_preserved_progress(root, bundle):
        return True
    _record_evidence(ledger, "not-put-back:uncommitted-changes", bundle.work_diff)
    return False


def quarantine_and_restore(
    root: Path,
    *,
    paths: tuple[str, ...],
    git: GitPlumbing,
    fs: FileQuarantine,
    ledger: AttemptLedger,
    state_dir: Path,
    clock: Clock,
) -> LadderStepResult:
    rung = CleanupLadderRung.QUARANTINE
    key = _rung_key(rung)
    _record_evidence(ledger, key, "intent")
    quarantine_dir = state_dir / "quarantine" / f"tick-{clock.now():.0f}"
    quarantined: list[str] = []
    for path in paths:
        dest = fs.rename_into_quarantine(root, quarantine_dir, path)
        if dest is None:
            value = f"impossible:rename-failed:{path}"
            _record_evidence(ledger, key, value)
            return LadderStepResult(
                rung,
                "impossible",
                value,
                quarantined_paths=tuple(quarantined),
                next_rung=CleanupLadderRung.FRESH_WORKTREE,
                evidence={key: value},
            )
        quarantined.append(dest)
    in_a_repository = folder_with_git(root) is not None
    progress = (
        preserve_integration_state(root, state_dir=state_dir, target="HEAD")
        if in_a_repository
        else None
    )
    if progress is None and in_a_repository:
        value = "failed:save-uncommitted-changes"
        _record_evidence(ledger, key, value)
        return LadderStepResult(
            rung, "failed", value, quarantined_paths=tuple(quarantined), evidence={key: value}
        )
    if not git.restore_tree_to_head(root):
        value = "failed:restore-tree-to-head"
        _record_evidence(ledger, key, value)
        return LadderStepResult(
            rung, "failed", value, quarantined_paths=tuple(quarantined), evidence={key: value}
        )
    if progress is not None:
        _put_changes_back(root, progress, ledger)
        _record_evidence(ledger, "preserved:bundle", progress.manifest_path)
    value = f"succeeded:quarantined={len(quarantined)}-paths"
    _record_evidence(ledger, key, value)
    _record_evidence(ledger, "preserved:quarantine", str(quarantine_dir))
    logger.info(
        "integration ladder rung 3: quarantined {} path(s) under {}; tree restored",
        len(quarantined),
        quarantine_dir,
    )
    return LadderStepResult(
        rung,
        "succeeded",
        value,
        quarantined_paths=tuple(quarantined),
        evidence={key: value},
    )


def rebuild_in_fresh_worktree(
    root: Path,
    *,
    target: str,
    branch: str,
    git: GitPlumbing,
    ledger: AttemptLedger,
    state_dir: Path,
    clock: Clock,
    preserved_ref: str | None = None,
    expected_target_sha: str | None = None,
) -> LadderStepResult:
    rung = CleanupLadderRung.FRESH_WORKTREE
    key = _rung_key(rung)
    _record_evidence(ledger, key, "intent")
    expected = (
        expected_target_sha if expected_target_sha is not None else git.target_sha(root, target)
    )
    original_head = git.head_sha(root)
    if expected is None:
        value = "failed:land:target-sha-unreadable"
        _record_evidence(ledger, key, value)
        return LadderStepResult(rung, "failed", value, evidence={key: value})
    digest = hashlib.sha256(f"{root}-{clock.now():.0f}".encode()).hexdigest()
    fresh_path = state_dir.parent / f"fresh-worktree-{digest[:8]}"
    in_a_repository = folder_with_git(root) is not None
    progress = (
        preserve_integration_state(root, state_dir=state_dir, target=target)
        if in_a_repository
        else None
    )
    steps: tuple[tuple[str, Callable[[], bool]], ...] = (
        (
            "save-uncommitted-changes",
            lambda: progress is not None or not in_a_repository,
        ),
        ("create-worktree", lambda: git.create_worktree(root, fresh_path, target)),
        (
            "apply-preserved",
            lambda: (
                True
                if preserved_ref is None
                else git.apply_preserved(root, fresh_path, preserved_ref)
            ),
        ),
    )
    for step_name, step in steps:
        if step():
            continue
        value = f"failed:{step_name}"
        _record_evidence(ledger, key, value)
        return LadderStepResult(rung, "failed", value, evidence={key: value})
    if progress is not None:
        _put_changes_back(fresh_path, progress, ledger)
        _record_evidence(ledger, "preserved:bundle", progress.manifest_path)
    land = git.land_in_worktree(root, fresh_path, target, expected_sha=expected)
    if land == "target-moved":
        value = "failed:land:target-moved-concurrently"
        _record_evidence(ledger, key, value)
        return LadderStepResult(rung, "failed", value, evidence={key: value})
    if land not in ("landed", "landed-already"):
        value = f"failed:land:{land}"
        _record_evidence(ledger, key, value)
        return LadderStepResult(rung, "failed", value, evidence={key: value})
    repoint = git.repoint_original(root, fresh_path, observed_sha=original_head)
    if repoint == "reset-failed":
        value = "failed:repoint-original"
        _record_evidence(ledger, key, value)
        return LadderStepResult(rung, "failed", value, evidence={key: value})
    not_now = "" if repoint == "repointed" else f":repoint-not-now:{repoint}"
    value = f"succeeded:fresh-worktree={fresh_path}{not_now}"
    _record_evidence(ledger, key, value)
    _record_evidence(ledger, "salvage:fresh_worktree_rebuild", "succeeded")
    _record_evidence(ledger, "preserved:fresh_worktree", str(fresh_path))
    logger.info(
        "integration ladder rung 4: rebuilt on {} at {}; target landed from there",
        target,
        fresh_path,
    )
    return LadderStepResult(rung, "succeeded", value, evidence={key: value})


_REMINDED_AT: dict[str, float] = {}


def _remind_once(
    failure: str,
    clock: Clock,
    remind: Callable[[str], None] | None,
) -> None:
    now = clock.now()
    last = _REMINDED_AT.get(failure)
    if last is not None and now - last < BACKOFF_CAP_SECONDS:
        return
    _REMINDED_AT[failure] = now
    message = (
        f"integration ladder rung 5: environment failure {failure}; adapted what "
        "is adaptable, backing off with capped exponential backoff and "
        "re-observing each tick; the run continues and never waits on a person"
    )
    if remind is not None:
        remind(message)
    else:
        logger.warning(message)


def _waiting_count(state: AttemptLedgerState, key: str) -> int:
    value = state.ladder_evidence.get(key, "")
    prefix = "waiting:n="
    if not value.startswith(prefix):
        return 0
    raw = value[len(prefix) :].split(":", 1)[0]
    return int(raw) if raw.isdecimal() else 0


def adapt_environment_and_retry(
    root: Path,
    *,
    git: GitPlumbing,
    fs: FileQuarantine,
    env: EnvironmentProbe,
    ledger: AttemptLedger,
    clock: Clock,
    state_dir: Path,
    remote: str = "origin",
    observe: Callable[[], str] | None = None,
    remind: Callable[[str], None] | None = None,
) -> LadderStepResult:
    rung = CleanupLadderRung.ENVIRONMENT_DEGRADE
    key = _rung_key(rung)
    attempts = _waiting_count(ledger.read(), key)
    _record_evidence(ledger, key, "intent")
    failure = env.failure_class(root, remote=remote)
    adapted: list[str] = []
    if failure == "safe_directory":
        if git.set_safe_directory(root):
            adapted.append("safe.directory")
    elif failure in ("read_only_fs", "disk_full"):
        pruned = fs.prune_regenerable_artifacts(state_dir)
        adapted.append(f"pruned-{len(pruned)}-artifacts")
        alternative = fs.alternative_state_dir(root)
        if alternative is not None:
            adapted.append(f"alt-state-dir={alternative}")
    elif failure == "missing_gitdir" and git.repair_gitdir(root):
        adapted.append("gitdir-repaired")
    delay = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * (1 << min(attempts, 10)))
    clock.sleep(delay)
    fresh = observe() if observe is not None else ""
    value = (
        f"waiting:n={attempts + 1}:failure={failure or 'none'}:"
        f"delay={delay}:adapted={','.join(adapted) or 'nothing'}:observed={fresh}"
    )
    _record_evidence(ledger, key, value)
    _remind_once(failure or "none", clock, remind)
    return LadderStepResult(rung, "waiting", value, evidence={key: value})


def preserved_copy_identity(
    step: LadderStepResult,
    state: AttemptLedgerState,
) -> str | None:
    identity = step.preserved_ref or step.preserved_sidecar
    if identity:
        return identity
    evidence = state.ladder_evidence
    return evidence.get(PRESERVED_COPY_LEDGER_KEY) or evidence.get(QUARANTINE_COPY_LEDGER_KEY)


def ensure_preserved_copy(
    root: Path,
    *,
    ledger: AttemptLedger,
    git: GitPlumbing | None = None,
    fs: FileQuarantine | None = None,
    state_dir: Path | None = None,
    is_landed: Callable[[str], bool] | None = None,
) -> LadderStepResult | None:
    if PRESERVED_COPY_LEDGER_KEY in ledger.read().ladder_evidence:
        return None
    return preserve_via_temp_index(
        root,
        git=git if git is not None else default_git_plumbing(),
        fs=fs if fs is not None else default_file_quarantine(),
        ledger=ledger,
        state_dir=state_dir if state_dir is not None else Path(root) / ".agent",
        is_landed=is_landed,
    )


def terminal_completion_message(
    record: IntegrationRecord,
    *,
    reason: str,
    observed_head: str | None,
    preserved_copy: str,
    proof_failures: tuple[str, ...] = (),
) -> str:
    status = landed_status(
        observed_head=observed_head,
        expected=expected_landed_facts(record),
        failures=proof_failures or (reason,),
        preserved=preserved_copy,
    )
    return f"Integration ladder terminal state: complete_in_place ({reason}); {status}"


def _wait_record(state: AttemptLedgerState) -> tuple[int, str] | None:
    from ralph.pipeline.integration_attempt_ledger import LAST_RESORT_WAIT_KEY

    raw = state.ladder_evidence.get(LAST_RESORT_WAIT_KEY)
    if raw is None:
        return None
    try:
        payload: object = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    since = payload.get("since_epoch_ms")
    signature = payload.get("blocking_signature")
    if isinstance(since, int) and not isinstance(since, bool) and isinstance(signature, str):
        return since, signature
    return None


def last_resort_wait_proof(
    *,
    ledger: AttemptLedger,
    eligibility: AgentFailureLedger,
    pools: tuple[_LastResortAgentPool, ...],
    blocking_signature: str,
    wait_seconds: float = LAST_RESORT_WAIT_SECONDS,
    epoch_now: Callable[[], float] = time.time,
) -> _LastResortWaitProof:
    from ralph.recovery.agent_failure_ledger import CoolingDown

    now_ms = int(epoch_now() * 1000)
    proofs: list[_LastResortAgentProof] = []
    for pool in pools:
        for agent in pool.agents:
            status = eligibility.agent_eligibility(pool.phase, agent)
            if isinstance(status, CoolingDown):
                proofs.append(
                    _LastResortAgentProof(
                        phase=pool.phase,
                        agent=agent,
                        tried=True,
                        outcome="cooling_down",
                        cooldown_until_ms=status.until_ms,
                        reason=status.reason,
                    )
                )
            else:
                proofs.append(
                    _LastResortAgentProof(
                        phase=pool.phase,
                        agent=agent,
                        tried=False,
                        outcome="eligible",
                        cooldown_until_ms=None,
                        reason=None,
                    )
                )
    all_tried_and_unavailable = bool(proofs) and all(proof.tried for proof in proofs)
    durable = _wait_record(ledger.read())
    since_ms: int | None = None
    if all_tried_and_unavailable:
        if durable is not None and durable[1] == blocking_signature:
            since_ms = durable[0]
        else:
            since_ms = now_ms
            payload: dict[str, int | str] = {
                "since_epoch_ms": since_ms,
                "blocking_signature": blocking_signature,
            }
            ledger.record_last_resort_wait(json.dumps(payload, sort_keys=True))
    elif durable is not None:
        cleared_payload: dict[str, int | str] = {
            "cleared_epoch_ms": now_ms,
            "blocking_signature": blocking_signature,
        }
        ledger.record_last_resort_wait(json.dumps(cleared_payload, sort_keys=True))
    wait_ms = max(0, int(wait_seconds * 1000))
    authorized = since_ms is not None and now_ms - since_ms > wait_ms
    next_proof: _LastResortAgentProof | None = None
    for candidate in proofs:
        candidate_until = candidate.cooldown_until_ms
        if candidate_until is None:
            continue
        current_until = None if next_proof is None else next_proof.cooldown_until_ms
        if current_until is None or candidate_until < current_until:
            next_proof = candidate
    proof = _LastResortWaitProof(
        continuously_unavailable_since_epoch_ms=since_ms,
        eligible_after_epoch_ms=(since_ms + wait_ms) if since_ms is not None else now_ms,
        next_eligible_agent=None if next_proof is None else next_proof.agent,
        next_eligible_at_ms=None if next_proof is None else next_proof.cooldown_until_ms,
        agents=tuple(proofs),
        blocking_signature=blocking_signature,
        authorized=authorized,
    )
    logger.info(
        "integration ladder last-resort wait: authorized={}; eligible after {}; next eligible {} at {}",
        proof.authorized,
        proof.eligible_after_epoch_ms,
        proof.next_eligible_agent or "none",
        proof.next_eligible_at_ms or "never",
    )
    return proof


def _last_resort_agent_wait(
    *,
    ledger: AttemptLedger,
    rung: CleanupLadderRung,
    key: str,
    agent_eligibility: AgentFailureLedger | None,
    agent_pools: tuple[_LastResortAgentPool, ...],
    fresh_signature: str,
    wait_seconds: float,
    epoch_now: Callable[[], float],
) -> LadderStepResult | None:
    if agent_eligibility is None or not agent_pools:
        return None
    wait_proof = last_resort_wait_proof(
        ledger=ledger,
        eligibility=agent_eligibility,
        pools=agent_pools,
        blocking_signature=fresh_signature,
        wait_seconds=wait_seconds,
        epoch_now=epoch_now,
    )
    proof_evidence = {
        f"agent:{proof.phase}:{proof.agent}": (
            f"tried={proof.tried};outcome={proof.outcome};"
            f"cooldown_until={proof.cooldown_until_ms};reason={proof.reason}"
        )
        for proof in wait_proof.agents
    }
    for proof_key, proof_value in proof_evidence.items():
        _record_evidence(ledger, proof_key, proof_value)
    if wait_proof.authorized:
        return None
    eligible = next(
        (proof for proof in wait_proof.agents if proof.outcome == "eligible"),
        None,
    )
    value = (
        f"waiting:agent-eligible:{eligible.phase}:{eligible.agent}"
        if eligible is not None
        else "waiting:all-agents-unavailable:"
        f"until={wait_proof.eligible_after_epoch_ms}:"
        f"next={wait_proof.next_eligible_agent or 'none'}:"
        f"next-at={wait_proof.next_eligible_at_ms or 'never'}"
    )
    _record_evidence(ledger, key, value)
    return LadderStepResult(rung, "waiting", value, evidence=proof_evidence)


def _complete_preservation_bundle(
    root: Path,
    *,
    git: GitPlumbing,
    fs: FileQuarantine,
    ledger: AttemptLedger,
    state_dir: Path,
    target: str,
    is_landed: Callable[[str], bool] | None,
) -> tuple[IntegrationPreservationBundle | None, str | None]:
    state = ledger.read()
    if PRESERVED_COPY_LEDGER_KEY not in state.ladder_evidence:
        compatibility_preservation = preserve_via_temp_index(
            root,
            git=git,
            fs=fs,
            ledger=ledger,
            state_dir=state_dir,
            is_landed=is_landed,
        )
        if compatibility_preservation.outcome == "failed":
            return None, f"failed:no-preserved-copy:{compatibility_preservation.reason}"
    preservation = preserve_integration_state(root, state_dir=state_dir, target=target)
    if preservation is None:
        return None, "failed:no-complete-preservation-bundle"
    return preservation, None


def _last_resort_tried_strategies(state: AttemptLedgerState) -> tuple[tuple[str, str], ...]:
    evidence = state.ladder_evidence
    tried: list[tuple[str, str]] = []
    for rung in CLEANUP_LADDER_ORDER[:-1]:
        key = f"rung:{_RUNG_ACTION_VALUE[rung]}"
        value = evidence.get(key)
        if value is not None:
            tried.append((key, value))
    for kind in SALVAGE_KINDS:
        key = f"salvage:{kind}"
        value = evidence.get(key)
        if value is not None:
            tried.append((key, value))
    return tuple(tried)


def _write_last_resort_defect(
    state_dir: Path,
    *,
    outcome: str,
    reason: str,
    decided_signature: str,
    fresh_signature: str,
    wait_seconds: float,
    tried: tuple[tuple[str, str], ...],
) -> Path:
    payload: dict[str, object] = {
        "epoch_ms": int(time.time() * 1000),
        "outcome": outcome,
        "reason": reason,
        "decided_signature": decided_signature,
        "blocking_signature": fresh_signature,
        "wait_seconds": wait_seconds,
        "failed_strategies": [
            f"{key}={value}" for key, value in tried if value.startswith(_FAILED_STRATEGY_PREFIXES)
        ],
        "tried_strategies": [f"{key}={value}" for key, value in tried],
    }
    path = state_dir / LAST_RESORT_DEFECT_LOG_FILENAME
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        existing = DEFAULT_FILE_BACKEND.read_text(path, encoding="utf-8")
    except (KeyError, OSError, UnicodeDecodeError):
        existing = ""
    if existing and not existing.endswith("\n"):
        existing = f"{existing}\n"
    line = json.dumps(payload, sort_keys=True)
    try:
        atomic_write_text_if_changed(
            DEFAULT_FILE_BACKEND,
            path,
            f"{existing}{line}\n",
            encoding="utf-8",
            tmp_path=path.with_name(f"{path.name}.staging"),
        )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning(
            "integration ladder rung 6 (last resort): used; the defect record at {} could "
            "not be written ({}); the recovery itself stands",
            path,
            exc,
        )
        return path
    logger.warning(
        "integration ladder rung 6 (last resort): used; defect recorded at {} against {}",
        path,
        payload["failed_strategies"],
    )
    return path


def last_resort_recovery(
    root: Path,
    *,
    git: GitPlumbing,
    fs: FileQuarantine,
    ledger: AttemptLedger,
    state_dir: Path,
    clock: Clock,
    feature_tip: str | None,
    target: str,
    branch: str,
    decided_signature: str,
    fresh_signature: str,
    paths: tuple[str, ...] = (),
    untracked_paths: tuple[str, ...] = (),
    in_progress_kind: InProgressKind = InProgressKind.NONE,
    is_landed: Callable[[str], bool] | None = None,
    budget: int = LADDER_ATTEMPT_BUDGET,
    terminal_when_disabled: bool = True,
    agent_eligibility: AgentFailureLedger | None = None,
    agent_pools: tuple[_LastResortAgentPool, ...] = (),
    wait_seconds: float = LAST_RESORT_WAIT_SECONDS,
    epoch_now: Callable[[], float] = time.time,
) -> LadderStepResult:
    rung = CleanupLadderRung.LAST_RESORT
    key = _rung_key(rung)
    _record_evidence(ledger, key, "intent")
    if not decided_signature:
        value = (
            LAST_RESORT_TERMINAL_NO_SIGNATURE
            if terminal_when_disabled
            else LAST_RESORT_DISABLED_NO_SIGNATURE
        )
        _record_evidence(ledger, key, value)
        logger.warning(
            "integration ladder rung 6 (last resort) is disabled for this caller: no "
            "re-observed blocking signature was supplied, so the hard reset never runs"
        )
        return LadderStepResult(
            rung, "terminal" if terminal_when_disabled else "failed", value, evidence={key: value}
        )
    state = ledger.read()
    preconditions = evaluate_last_resort_preconditions(
        state, decided_signature=decided_signature, fresh_signature=fresh_signature, budget=budget
    )
    tried = _last_resort_tried_strategies(state)
    for name, evidence_value in preconditions.items():
        _record_evidence(ledger, f"precondition:{name}", evidence_value)
    unmet = next((name for name, value in preconditions.items() if value.startswith("unmet")), None)
    if unmet is not None:
        value = f"failed:precondition-unmet:{unmet}"
        _record_evidence(ledger, key, value)
        return LadderStepResult(rung, "failed", value, evidence=preconditions)

    agent_wait = _last_resort_agent_wait(
        ledger=ledger,
        rung=rung,
        key=key,
        agent_eligibility=agent_eligibility,
        agent_pools=agent_pools,
        fresh_signature=fresh_signature,
        wait_seconds=wait_seconds,
        epoch_now=epoch_now,
    )
    if agent_wait is not None:
        return agent_wait

    preservation, preservation_failure = _complete_preservation_bundle(
        root,
        git=git,
        fs=fs,
        ledger=ledger,
        state_dir=state_dir,
        target=target,
        is_landed=is_landed,
    )
    if preservation is None:
        value = preservation_failure or "failed:no-complete-preservation-bundle"
        _record_evidence(ledger, key, value)
        return LadderStepResult(rung, "failed", value, evidence=preconditions)
    _record_evidence(ledger, "preserved:bundle", preservation.manifest_path)

    if in_progress_kind is not InProgressKind.NONE and not git.abort_operation(
        root, in_progress_kind
    ):
        git.remove_operation_state(root, in_progress_kind)

    if feature_tip is not None and git.ref_is_readable(root, feature_tip):
        tip = feature_tip
    else:
        tip = target
    if not git.reset_hard(root, tip) and not (
        git.recreate_worktree(root, branch) and git.reset_hard(root, tip)
    ):
        value = f"failed:reset-hard:{tip}"
        _record_evidence(ledger, key, value)
        _write_last_resort_defect(
            state_dir,
            outcome="failed",
            reason=value,
            decided_signature=decided_signature,
            fresh_signature=fresh_signature,
            wait_seconds=wait_seconds,
            tried=tried,
        )
        return LadderStepResult(rung, "failed", value, evidence=preconditions)
    carried, carry_failures = carry_preserved_commits(root, preservation)
    if not _put_changes_back(root, preservation, ledger):
        carry_failures += (f"uncommitted changes, saved in {preservation.work_diff}",)
    carry_record = {
        "bundle": preservation.manifest_path,
        "carried": carried,
        "not_carried": carry_failures,
        "next_phase": "planning",
    }
    carry_path = Path(preservation.manifest_path).with_name("planning-handoff.json")
    write_text_if_changed(
        DEFAULT_FILE_BACKEND, carry_path, json.dumps(carry_record, indent=2), encoding="utf-8"
    )
    _record_evidence(ledger, "preserved:planning-handoff", str(carry_path))
    git.clean_untracked(root, untracked_paths)
    removed_locks = git.remove_stale_locks(root)
    value = f"succeeded:reset-hard-to={tip}:locks-removed={len(removed_locks)}"
    _record_evidence(ledger, key, value)
    _write_last_resort_defect(
        state_dir,
        outcome="succeeded",
        reason=value,
        decided_signature=decided_signature,
        fresh_signature=fresh_signature,
        wait_seconds=wait_seconds,
        tried=tried,
    )
    logger.warning(
        "integration ladder rung 6 (last resort): reset --hard to {}; blocking "
        "untracked paths cleaned; preserved refs and sidecars untouched",
        tip,
    )
    return LadderStepResult(rung, "succeeded", value, evidence=preconditions)


def _refuse_without_preserved_copy(
    root: Path,
    *,
    rung: CleanupLadderRung,
    ledger: AttemptLedger,
    git: GitPlumbing,
    fs: FileQuarantine,
    state_dir: Path,
    is_landed: Callable[[str], bool] | None,
) -> LadderStepResult | None:
    preserved = ensure_preserved_copy(
        root,
        ledger=ledger,
        git=git,
        fs=fs,
        state_dir=state_dir,
        is_landed=is_landed,
    )
    if preserved is None or preserved.outcome != "failed":
        return None
    value = f"failed:no-preserved-copy:{preserved.reason}"
    _record_evidence(ledger, _rung_key(rung), value)
    logger.warning(
        "integration ladder rung {}: refused; no durable preserved copy could be "
        "created ({}), so no destructive cleanup runs",
        rung.value,
        preserved.reason,
    )
    return LadderStepResult(rung, "failed", value, evidence={_rung_key(rung): value})


def _shared_rung_result(
    ledger: AttemptLedger,
    rung: CleanupLadderRung,
    key: str,
) -> LadderStepResult | None:
    shared_value = ledger.read_rung_result(key)
    if shared_value is None:
        return None
    try:
        shared_payload: object = json.loads(shared_value)
    except ValueError:
        return None
    if not isinstance(shared_payload, dict):
        return None
    outcome = shared_payload.get("outcome")
    reason = shared_payload.get("reason")
    if not isinstance(reason, str):
        return None
    outcomes: dict[str, LadderOutcome] = {
        "succeeded": "succeeded",
        "failed": "failed",
        "impossible": "impossible",
        "waiting": "waiting",
        "terminal": "terminal",
    }
    if not isinstance(outcome, str) or outcome not in outcomes:
        return None
    shared_outcome = outcomes[outcome]
    return LadderStepResult(
        rung,
        shared_outcome,
        f"shared:{reason}",
        evidence={"shared_rung_result": key},
        post_condition=_RUNG_POST_CONDITIONS[rung],
        post_condition_verified=shared_outcome == "succeeded",
    )


def _default_post_condition_verifier(
    *,
    condition: RungPostCondition,
    pre_observation: str | None,
    post_observation: str | None,
    pre_head: str | None,
    post_head: str | None,
    pre_paths: tuple[str, ...] | None,
    post_paths: tuple[str, ...] | None,
    landed: bool,
    durable_copy: bool,
) -> bool:
    def _both_present(a: object, b: object) -> bool:
        return a is not None and b is not None

    def _head_moved() -> bool:
        return _both_present(pre_head, post_head) and pre_head != post_head

    def _first_tracked_change(*tracked: tuple[object, object]) -> bool:
        for pre, post in tracked:
            if _both_present(pre, post):
                return pre != post
        return _head_moved()

    checks: dict[RungPostCondition, Callable[[], bool]] = {
        RungPostCondition.BLOCKING_OBSERVATION_CHANGED: lambda: _first_tracked_change(
            (pre_observation, post_observation), (pre_paths, post_paths)
        ),
        RungPostCondition.TIP_MOVED: _head_moved,
        RungPostCondition.BRANCH_LANDED: lambda: landed,
        RungPostCondition.STOP_GONE: lambda: _first_tracked_change(
            (pre_observation, post_observation)
        ),
        RungPostCondition.DURABLE_COPY_CREATED: lambda: durable_copy,
    }
    check = checks.get(condition)
    return check() if check is not None else False


def _observed_post_condition_verifier(
    root: Path,
    *,
    plumbing: GitPlumbing,
    observe: Callable[[], str],
    target: str,
    is_landed: Callable[[str], bool] | None,
    expected_target_sha: str | None,
) -> Callable[[RungPostCondition], bool]:
    pre_observation = observe()
    pre_head = plumbing.head_sha(root)
    pre_paths = plumbing.changed_paths(root)
    pre_target = (
        expected_target_sha
        if expected_target_sha is not None
        else plumbing.target_sha(root, target)
    )

    def _verify(condition: RungPostCondition) -> bool:
        post_head = plumbing.head_sha(root)
        post_target = plumbing.target_sha(root, target)
        landed = bool(post_head is not None and is_landed is not None and is_landed(post_head))
        if not landed and pre_target is not None and post_target is not None:
            landed = post_target != pre_target
        return _default_post_condition_verifier(
            condition=condition,
            pre_observation=pre_observation,
            post_observation=observe(),
            pre_head=pre_head,
            post_head=post_head,
            pre_paths=pre_paths,
            post_paths=plumbing.changed_paths(root),
            landed=landed,
            durable_copy=False,
        )

    return _verify


def _finish_rung(
    result: LadderStepResult,
    *,
    rung: CleanupLadderRung,
    ledger: AttemptLedger,
    shared_key: str | None,
    verify_post_condition: Callable[[RungPostCondition], bool] | None,
) -> LadderStepResult:
    condition = _RUNG_POST_CONDITIONS[rung]
    if result.outcome != "succeeded":
        final = replace(result, post_condition=condition)
    elif verify_post_condition is None or verify_post_condition(condition):
        final = replace(result, post_condition=condition, post_condition_verified=True)
    else:
        value = f"failed:post-condition:{condition.value}"
        _record_evidence(ledger, _rung_key(rung), value)
        _record_evidence(ledger, f"failed:post-condition:{_RUNG_ACTION_VALUE[rung]}", value)
        _record_evidence(ledger, f"failed:post-condition:{rung.name.lower()}", value)
        final = LadderStepResult(
            rung,
            "failed",
            value,
            preserved_ref=result.preserved_ref,
            preserved_sidecar=result.preserved_sidecar,
            quarantined_paths=result.quarantined_paths,
            next_rung=_next_enabled_rung(rung, frozenset(CLEANUP_LADDER_ORDER)),
            evidence={
                **result.evidence,
                _rung_key(rung): value,
                f"failed:post-condition:{_RUNG_ACTION_VALUE[rung]}": value,
                f"failed:post-condition:{rung.name.lower()}": value,
            },
            post_condition=condition,
            post_condition_verified=False,
        )
    if shared_key is not None:
        published_payload: dict[str, str] = {
            "outcome": final.outcome,
            "reason": final.reason,
        }
        ledger.publish_rung_result(shared_key, json.dumps(published_payload, sort_keys=True))
    return final


def _resolve_shared_key(
    rung: CleanupLadderRung,
    ledger: AttemptLedger,
    root: Path,
    target: str,
    plumbing: GitPlumbing,
    feature_tip: str | None,
    paths: tuple[str, ...],
    decided_signature: str,
    fresh_signature: str,
    shared_target_tip: str | None,
    shared_vendor_pointer: str | None,
    shared_conflicting_paths: tuple[str, ...] | None,
    expected_target_sha: str | None,
) -> tuple[str | None, LadderStepResult | None]:
    from ralph.pipeline.integration_attempt_ledger import shared_rung_result_key

    target_tip = shared_target_tip or expected_target_sha
    if (
        target_tip is None
        and (
            shared_vendor_pointer is not None
            or feature_tip is not None
            or shared_conflicting_paths is not None
            or paths
        )
        and (rung is not CleanupLadderRung.LAST_RESORT or decided_signature or fresh_signature)
    ):
        target_tip = plumbing.target_sha(root, target)
    if target_tip is None:
        return None, None
    identity = shared_rung_result_key(
        target_tip,
        shared_vendor_pointer if shared_vendor_pointer is not None else feature_tip,
        paths if shared_conflicting_paths is None else shared_conflicting_paths,
    )
    shared_key = f"{identity}:{rung.value}"
    shared_result = _shared_rung_result(ledger, rung, shared_key)
    return shared_key, shared_result


def run_ladder_rung(
    rung: CleanupLadderRung,
    *,
    root: Path,
    ledger: AttemptLedger,
    git: GitPlumbing | None = None,
    fs: FileQuarantine | None = None,
    env: EnvironmentProbe | None = None,
    clock: Clock | None = None,
    state_dir: Path | None = None,
    paths: tuple[str, ...] = (),
    untracked_paths: tuple[str, ...] = (),
    target: str = "main",
    branch: str = "feature",
    feature_tip: str | None = None,
    in_progress_kind: InProgressKind = InProgressKind.NONE,
    decided_signature: str = "",
    fresh_signature: str = "",
    is_landed: Callable[[str], bool] | None = None,
    observe: Callable[[], str] | None = None,
    remind: Callable[[str], None] | None = None,
    owning_worktree: str | None = None,
    remote: str = "origin",
    budget: int = LADDER_ATTEMPT_BUDGET,
    expected_target_sha: str | None = None,
    terminal_when_disabled: bool = False,
    verify_post_condition: Callable[[RungPostCondition], bool] | None = None,
    shared_target_tip: str | None = None,
    shared_vendor_pointer: str | None = None,
    shared_conflicting_paths: tuple[str, ...] | None = None,
    agent_eligibility: AgentFailureLedger | None = None,
    agent_pools: tuple[_LastResortAgentPool, ...] = (),
    last_resort_wait_seconds: float = LAST_RESORT_WAIT_SECONDS,
    epoch_now: Callable[[], float] = time.time,
) -> LadderStepResult:
    plumbing = git if git is not None else default_git_plumbing()
    quarantine = fs if fs is not None else default_file_quarantine()
    probe = env if env is not None else default_environment_probe()
    ladder_clock = clock if clock is not None else current_clock()
    ralph_state = state_dir if state_dir is not None else Path(root) / ".agent"
    shared_key, shared_result = _resolve_shared_key(
        rung=rung,
        ledger=ledger,
        root=root,
        target=target,
        plumbing=plumbing,
        feature_tip=feature_tip,
        paths=paths,
        decided_signature=decided_signature,
        fresh_signature=fresh_signature,
        shared_target_tip=shared_target_tip,
        shared_vendor_pointer=shared_vendor_pointer,
        shared_conflicting_paths=shared_conflicting_paths,
        expected_target_sha=expected_target_sha,
    )
    if shared_result is not None:
        return shared_result
    active_verifier = (
        verify_post_condition
        if verify_post_condition is not None or observe is None
        else _observed_post_condition_verifier(
            root,
            plumbing=plumbing,
            observe=observe,
            target=target,
            is_landed=is_landed,
            expected_target_sha=expected_target_sha,
        )
    )
    result: LadderStepResult
    if rung is CleanupLadderRung.NORMAL_CLEANUP:
        from ralph.pipeline.integration_cleanup import run_normal_cleanup_rung

        outcome, value = run_normal_cleanup_rung(root, target=target)
        _record_evidence(ledger, _rung_key(rung), value)
        result = LadderStepResult(rung, outcome, value, evidence={_rung_key(rung): value})
    elif rung is CleanupLadderRung.ALTERNATE_PRESERVATION:
        result = preserve_via_temp_index(
            root,
            git=plumbing,
            fs=quarantine,
            ledger=ledger,
            state_dir=ralph_state,
            owning_worktree=owning_worktree,
            is_landed=is_landed,
        )
    elif rung is CleanupLadderRung.QUARANTINE:
        refusal = _refuse_without_preserved_copy(
            root,
            rung=rung,
            ledger=ledger,
            git=plumbing,
            fs=quarantine,
            state_dir=ralph_state,
            is_landed=is_landed,
        )
        if refusal is not None:
            result = refusal
        else:
            result = quarantine_and_restore(
                root,
                paths=paths,
                git=plumbing,
                fs=quarantine,
                ledger=ledger,
                state_dir=ralph_state,
                clock=ladder_clock,
            )
    elif rung is CleanupLadderRung.FRESH_WORKTREE:
        refusal = _refuse_without_preserved_copy(
            root,
            rung=rung,
            ledger=ledger,
            git=plumbing,
            fs=quarantine,
            state_dir=ralph_state,
            is_landed=is_landed,
        )
        if refusal is not None:
            result = refusal
        else:
            result = rebuild_in_fresh_worktree(
                root,
                target=target,
                branch=branch,
                git=plumbing,
                ledger=ledger,
                state_dir=ralph_state,
                clock=ladder_clock,
                preserved_ref=feature_tip,
                expected_target_sha=expected_target_sha,
            )
    elif rung is CleanupLadderRung.ENVIRONMENT_DEGRADE:
        result = adapt_environment_and_retry(
            root,
            git=plumbing,
            fs=quarantine,
            env=probe,
            ledger=ledger,
            clock=ladder_clock,
            state_dir=ralph_state,
            remote=remote,
            observe=observe,
            remind=remind,
        )
    else:
        preserved = (
            ensure_preserved_copy(
                root,
                ledger=ledger,
                git=plumbing,
                fs=quarantine,
                state_dir=ralph_state,
                is_landed=is_landed,
            )
            if decided_signature
            else None
        )
        if preserved is not None and preserved.outcome == "failed":
            value = LAST_RESORT_REFUSED_NO_PRESERVED_COPY
            _record_evidence(ledger, _rung_key(rung), value)
            logger.warning(
                "integration ladder rung 6 (last resort): refused; no durable preserved "
                "copy could be created ({}), so the hard reset never runs",
                preserved.reason,
            )
            result = LadderStepResult(rung, "terminal", value, evidence={_rung_key(rung): value})
        else:
            result = last_resort_recovery(
                root,
                git=plumbing,
                fs=quarantine,
                ledger=ledger,
                state_dir=ralph_state,
                clock=ladder_clock,
                feature_tip=feature_tip,
                target=target,
                branch=branch,
                decided_signature=decided_signature,
                fresh_signature=fresh_signature,
                paths=paths,
                untracked_paths=untracked_paths,
                in_progress_kind=in_progress_kind,
                is_landed=is_landed,
                budget=budget,
                terminal_when_disabled=terminal_when_disabled,
                agent_eligibility=agent_eligibility,
                agent_pools=agent_pools,
                wait_seconds=last_resort_wait_seconds,
                epoch_now=epoch_now,
            )
    return _finish_rung(
        result,
        rung=rung,
        ledger=ledger,
        shared_key=shared_key,
        verify_post_condition=active_verifier,
    )


def default_git_plumbing() -> GitPlumbing:
    from ralph.pipeline._integration_ladder_adapters import _ProductionGitPlumbing

    return _ProductionGitPlumbing()


def reap_worktree_stale_locks(git_dir: Path, common_dir: Path) -> tuple[str, ...]:
    from ralph.pipeline._integration_ladder_adapters import reap_ladder_stale_locks

    return reap_ladder_stale_locks(git_dir, common_dir)


def default_file_quarantine() -> FileQuarantine:
    from ralph.pipeline._integration_ladder_adapters import _ProductionFileQuarantine

    return _ProductionFileQuarantine()


def default_environment_probe() -> EnvironmentProbe:
    from ralph.pipeline._integration_ladder_adapters import _ProductionEnvironmentProbe

    return _ProductionEnvironmentProbe()
