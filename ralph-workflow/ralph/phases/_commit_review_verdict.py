from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Final, cast

from loguru import logger

from ralph._typed_attrs import attr_or_none, read_attr
from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.proposal_seal import is_the_approved_change
from ralph.phases._commit_review_catalog import (
    COMMIT_REVIEW_IDENTITY_COUNTER,
    DEFAULT_IDENTITY_MAX,
)
from ralph.phases._commit_review_events import (
    CommitReviewEvent,
    CommitReviewGateFailed,
    CommitReviewLoopback,
    CommitReviewRejected,
)
from ralph.phases._commit_review_outcome import build_unapplied_retry_hint
from ralph.phases.required_artifacts import retry_hint_path
from ralph.policy.models._loop_counter_config import LoopCounterConfig
from ralph.policy.models._pipeline_policy import PipelinePolicy

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.git.proposal_seal import Seal
    from ralph.phases import PhaseContext
    from ralph.phases._commit_review_actions import CommitReviewApplyReport
    from ralph.phases.commit_review import CommitReviewParsedArtifact
    from ralph.pipeline.events import Event

_IDENTITY_STATE_PATH = ".agent/tmp/commit_review_identity.json"

_TREE_SHA_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[0-9a-fA-F]{40}$")

_MAX_IDENTITY_FINGERPRINTS: Final[int] = 32
_UNKNOWN_BASE: Final[str] = ""
_ANOTHER_BASE: Final[str] = "another-base"
_REVIEWS_ON_ANOTHER_BASE: Final[int] = 2


def _verdict_failure(artifact: CommitReviewParsedArtifact) -> CommitReviewGateFailed | None:
    verdict = artifact.verdict
    if verdict is None:
        return CommitReviewGateFailed(
            detail="Missing 'verdict' in commit_review artifact; must be 'approve' or 'reject'"
        )
    if verdict not in ("approve", "reject"):
        return CommitReviewGateFailed(
            detail=f"Invalid verdict {verdict!r}, must be 'approve' or 'reject'"
        )
    return None


def _reviewed_base(ctx: PhaseContext, context_path: str) -> str | None:
    if not ctx.workspace.exists(context_path):
        return None
    try:
        context: object = json.loads(ctx.workspace.read(context_path))
    except (OSError, RuntimeError, ValueError, KeyError):
        return _UNKNOWN_BASE
    base: object = context.get("base_sha") if isinstance(context, dict) else None
    return base if isinstance(base, str) and _TREE_SHA_PATTERN.fullmatch(base) else _UNKNOWN_BASE


def _is_the_reviewed_change(
    repo_root: Path, reviewed_base: str | None, reviewed_tree: str, seal: Seal
) -> bool:
    if not reviewed_base or seal.base_sha is None or reviewed_base == seal.base_sha:
        return False
    try:
        same = is_the_approved_change(
            repo_root,
            approved_base=reviewed_base,
            approved_tree=reviewed_tree,
            base=seal.base_sha,
            tree=seal.tree_sha,
        )
    except GIT_FAILURES as exc:
        logger.warning("Could not compare the reviewed change with the sealed one: {}", exc)
        return False
    if same:
        logger.info(
            "The base moved from {} to {} during the review; the change itself is still exactly "
            "the reviewed one, so the verdict counts",
            reviewed_base[:8],
            seal.base_sha[:8],
        )
    return same


def _tree_binding_fault(
    repo_root: Path,
    artifact: CommitReviewParsedArtifact,
    seal: Seal,
    reviewed_base: str | None,
) -> str | None:
    tree_sha = artifact.tree_sha
    if tree_sha is None or not tree_sha.strip():
        return "absent"
    if not _TREE_SHA_PATTERN.fullmatch(tree_sha.strip()):
        return "invalid"
    reviewed_tree = tree_sha.strip()
    same_tree = reviewed_tree == seal.tree_sha
    same_base = reviewed_base in (None, seal.base_sha or _UNKNOWN_BASE)
    if (same_tree and same_base) or _is_the_reviewed_change(
        repo_root, reviewed_base, reviewed_tree, seal
    ):
        return None
    return _ANOTHER_BASE if same_tree else "stale"


def _tree_binding_hint(
    fault: str,
    artifact: CommitReviewParsedArtifact,
    seal: Seal,
) -> str:
    if fault == _ANOTHER_BASE:
        return (
            f"Commit review for another base: the files are still those of tree {seal.tree_sha}, "
            f"but the proposal is now compared with commit {seal.base_sha}, and that is not "
            "known to be the commit it was reviewed against. The proposal may now undo changes "
            "that others have landed; review its current diff again."
        )
    if fault == "stale":
        return (
            f"Stale commit review: artifact tree SHA {artifact.tree_sha!r} "
            f"does not match current sealed proposal tree SHA {seal.tree_sha!r}; "
            "re-review the current tree."
        )
    if fault == "invalid":
        return (
            f"Invalid commit review: artifact tree SHA {artifact.tree_sha!r} is not a "
            "40-character hex tree SHA; re-review the current tree and submit the "
            f"artifact with tree_sha: {seal.tree_sha}."
        )
    return (
        "Unbound commit review: the artifact carries no 'tree_sha', so the verdict names "
        "no tree it judged; re-review the current tree and submit the artifact with "
        f"tree_sha: {seal.tree_sha}."
    )


def _review_again_for_another_base(
    ctx: PhaseContext, phase_name: str, artifact: CommitReviewParsedArtifact, seal: Seal
) -> list[Event | CommitReviewEvent]:
    fingerprint = f"tree-binding:{_ANOTHER_BASE}:{seal.ref}"
    if charge_identity(ctx, phase_name, fingerprint, limit=_REVIEWS_ON_ANOTHER_BASE):
        reason = (
            f"The branch moved to commit {seal.base_sha} without this working copy being updated, "
            "also during the repeated review, so the proposal may undo changes that others have "
            "landed. Compare the working copy with HEAD, bring in what landed, and keep your own "
            "changes."
        )
        logger.warning("{}: {}", phase_name, reason)
        return [
            CommitReviewRejected(
                reason=reason,
                ref=seal.ref,
                hard=True,
                fixable_in_place=True,
                note="the branch moved and the working copy was not updated",
            )
        ]
    hint = _tree_binding_hint(_ANOTHER_BASE, artifact, seal)
    logger.warning("{}: {}", phase_name, hint)
    return [CommitReviewLoopback(hint=hint)]


def _tree_binding_events(
    ctx: PhaseContext,
    phase_name: str,
    fault: str,
    artifact: CommitReviewParsedArtifact,
    seal: Seal,
) -> list[Event | CommitReviewEvent]:
    if fault == _ANOTHER_BASE:
        return _review_again_for_another_base(ctx, phase_name, artifact, seal)
    fingerprint = f"tree-binding:{fault}:{seal.tree_sha}"
    if charge_identity(ctx, phase_name, fingerprint):
        detail = (
            "Commit review verdict stayed unbound to the sealed proposal tree after the "
            f"identical no-progress bound ({fingerprint}); treating it as a reviewer "
            "malfunction"
        )
        logger.error("{}: {}", phase_name, detail)
        return [CommitReviewGateFailed(detail=detail)]
    hint = _tree_binding_hint(fault, artifact, seal)
    logger.warning("{}: {}", phase_name, hint)
    return [CommitReviewLoopback(hint=hint)]


def _rebind_verdict_to_sealed_tree(
    artifact: CommitReviewParsedArtifact,
    seal: Seal,
) -> CommitReviewParsedArtifact:
    return replace(artifact, tree_sha=seal.tree_sha)


def maybe_succeed_after_identity_bound(
    ctx: PhaseContext,
    phase_name: str,
    *,
    fingerprint: str,
    events: list[Event | CommitReviewEvent],
) -> list[Event | CommitReviewEvent]:
    if charge_identity(ctx, phase_name, fingerprint):
        logger.warning(
            "{}: identical no-progress bound reached; failing the commit review gate",
            phase_name,
        )
        return [
            CommitReviewGateFailed(
                detail=(
                    f"Commit review artifact missing or invalid after the identical "
                    f"no-progress bound ({fingerprint}); treating it as a reviewer malfunction"
                )
            )
        ]
    return events


def artifact_digest(ctx: PhaseContext, artifact_path: str) -> str:
    if not ctx.workspace.exists(artifact_path):
        return "missing"
    try:
        raw = ctx.workspace.read(artifact_path)
    except (OSError, RuntimeError, ValueError, KeyError):
        return "unreadable"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def charge_identity(
    ctx: PhaseContext, phase_name: str, fingerprint: str, *, limit: int | None = None
) -> bool:
    counts = _read_identity_counts(ctx)
    key = f"{phase_name}|{fingerprint}"
    count = counts.get(key, 0) + 1
    counts[key] = count
    _write_identity_counts(ctx, counts)
    return count >= (_identity_max(ctx) if limit is None else limit)


def _identity_max(ctx: PhaseContext) -> int:
    policy: object = ctx.pipeline_policy
    if isinstance(policy, PipelinePolicy):
        cfg = policy.loop_counters.get(COMMIT_REVIEW_IDENTITY_COUNTER)
        parsed = DEFAULT_IDENTITY_MAX if cfg is None else cfg.default_max
    else:
        parsed = _identity_max_from_untyped_policy(policy)
    if parsed <= 0:
        return DEFAULT_IDENTITY_MAX
    return parsed


def _attr_or(obj: object, name: str, default: object) -> object:
    try:
        value: object = object.__getattribute__(obj, name)
    except AttributeError:
        return default
    return value


def _identity_max_from_untyped_policy(policy: object) -> int:
    counters = attr_or_none(policy, "loop_counters")
    if not isinstance(counters, dict):
        return DEFAULT_IDENTITY_MAX
    cfg_obj = cast("object", counters.get(COMMIT_REVIEW_IDENTITY_COUNTER))
    if cfg_obj is None:
        return DEFAULT_IDENTITY_MAX
    if isinstance(cfg_obj, LoopCounterConfig):
        return cfg_obj.default_max
    raw = read_attr(cfg_obj, "default_max", DEFAULT_IDENTITY_MAX)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return DEFAULT_IDENTITY_MAX
    return raw


def _read_identity_counts(ctx: PhaseContext) -> dict[str, int]:
    if not ctx.workspace.exists(_IDENTITY_STATE_PATH):
        return {}
    try:
        loaded: object = json.loads(ctx.workspace.read(_IDENTITY_STATE_PATH))
    except (OSError, RuntimeError, ValueError, KeyError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    raw = loaded.get("counts")
    if not isinstance(raw, dict):
        return {}
    counts: dict[str, int] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            continue
        counts[key] = value
    return counts


def _write_identity_counts(ctx: PhaseContext, counts: dict[str, int]) -> None:
    retained = dict(list(counts.items())[-_MAX_IDENTITY_FINGERPRINTS:])
    payload = {"counts": retained}
    try:
        ctx.workspace.write(_IDENTITY_STATE_PATH, json.dumps(payload))
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("Failed to persist commit-review identity state: {}", exc)


def persist_unapplied_hint(
    ctx: PhaseContext,
    phase_name: str,
    report: CommitReviewApplyReport,
) -> None:
    hint = build_unapplied_retry_hint(report)
    if hint:
        _persist_retry_hint(ctx, phase_name, hint)


def persist_unconfirmed_rejection_hint(
    ctx: PhaseContext,
    phase_name: str,
    reason: str | None,
    unconfirmed: tuple[str, ...],
) -> None:
    missing = ", ".join(unconfirmed) or "no changed file or exact count is cited"
    _persist_retry_hint(
        ctx,
        phase_name,
        "The previous review rejected this same proposal, but Ralph could not confirm every "
        "citation in its reason against the pending diff, so that verdict did not count. "
        f"Not confirmed: {missing}. Judge the proposal on its merits: this is no reason to "
        "approve it. If the concern holds, reject again and cite changed files by their full "
        f"repository path. The previous reason was: {reason or '(none)'}",
    )


def _persist_retry_hint(ctx: PhaseContext, phase_name: str, hint: str) -> None:
    try:
        ctx.workspace.write(
            retry_hint_path(
                phase_name,
                pipeline_policy=ctx.pipeline_policy
                if isinstance(ctx.pipeline_policy, PipelinePolicy)
                else None,
            ),
            hint,
        )
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("Failed to persist commit-review retry hint: {}", exc)


__all__ = [
    "artifact_digest",
    "charge_identity",
    "maybe_succeed_after_identity_bound",
    "persist_unapplied_hint",
    "persist_unconfirmed_rejection_hint",
]
