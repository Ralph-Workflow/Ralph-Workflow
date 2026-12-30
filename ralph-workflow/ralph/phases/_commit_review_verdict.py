from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Final, cast

from loguru import logger

from ralph._typed_attrs import attr_or_none, read_attr
from ralph.phases._commit_review_catalog import (
    COMMIT_REVIEW_IDENTITY_COUNTER,
    DEFAULT_IDENTITY_MAX,
)
from ralph.phases._commit_review_events import (
    CommitReviewEvent,
    CommitReviewGateFailed,
    CommitReviewLoopback,
)
from ralph.phases._commit_review_outcome import build_unapplied_retry_hint
from ralph.phases.required_artifacts import retry_hint_path
from ralph.policy.models._loop_counter_config import LoopCounterConfig
from ralph.policy.models._pipeline_policy import PipelinePolicy

if TYPE_CHECKING:
    from ralph.git.proposal_seal import Seal
    from ralph.phases import PhaseContext
    from ralph.phases._commit_review_actions import CommitReviewApplyReport
    from ralph.phases.commit_review import CommitReviewParsedArtifact
    from ralph.pipeline.events import Event

_IDENTITY_STATE_PATH = ".agent/tmp/commit_review_identity.json"

_TREE_SHA_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[0-9a-fA-F]{40}$")

_MAX_IDENTITY_FINGERPRINTS: Final[int] = 32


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


def _tree_binding_fault(
    artifact: CommitReviewParsedArtifact,
    seal: Seal,
) -> str | None:
    tree_sha = artifact.tree_sha
    if tree_sha is None or not tree_sha.strip():
        return "absent"
    if not _TREE_SHA_PATTERN.fullmatch(tree_sha.strip()):
        return "invalid"
    if tree_sha.strip() != seal.tree_sha:
        return "stale"
    return None


def _tree_binding_hint(
    fault: str,
    artifact: CommitReviewParsedArtifact,
    seal: Seal,
) -> str:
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


def _tree_binding_events(
    ctx: PhaseContext,
    phase_name: str,
    fault: str,
    artifact: CommitReviewParsedArtifact,
    seal: Seal,
) -> list[Event | CommitReviewEvent]:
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


def charge_identity(ctx: PhaseContext, phase_name: str, fingerprint: str) -> bool:
    counts = _read_identity_counts(ctx)
    key = f"{phase_name}|{fingerprint}"
    count = counts.get(key, 0) + 1
    counts[key] = count
    _write_identity_counts(ctx, counts)
    return count >= _identity_max(ctx)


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
