from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from git import GitError, InvalidGitRepositoryError, Repo
from loguru import logger

from ralph._typed_attrs import read_attr
from ralph.git.commit_review import (
    add_to_git_exclude,
    delete_file_from_repo,
    ensure_git_initialized,
    untrack_engine_internal_files,
)
from ralph.git.operations import append_to_gitignore
from ralph.git.proposal_seal import DiffEntry, Seal, diff_tree, seal_pending
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts._commit_review_action import CommitReviewAction
from ralph.mcp.artifacts.citation_verifier import verify_reject_citations
from ralph.mcp.artifacts.markdown import parse_markdown_document
from ralph.phases._agent_internal_paths import is_agent_internal_path
from ralph.phases._commit_review_actions import (
    CommitReviewApplyReport,
    _CommitReviewLike,
    apply_commit_review_actions,
)
from ralph.phases._commit_review_approved_deletions import (
    approved_deletions_for_run as _approved_deletions_for_run,
)
from ralph.phases._commit_review_catalog import (
    GENERATED_TEXT_DIRECTORIES as _GENERATED_TEXT_DIRECTORIES,
)
from ralph.phases._commit_review_catalog import (
    GENERATED_TEXT_EXTENSIONS,
    LOCKFILE_BASENAMES,
    TEMPORARY_SUFFIXES,
)
from ralph.phases._commit_review_catalog import (
    GENERATED_TEXT_MARKERS as _GENERATED_TEXT_MARKERS,
)
from ralph.phases._commit_review_catalog import (
    HOUSEKEEPING_BASENAMES as _HOUSEKEEPING_BASENAMES,
)
from ralph.phases._commit_review_catalog import (
    PROTECTED_BASENAMES as _PROTECTED_BASENAMES,
)
from ralph.phases._commit_review_catalog import (
    SOURCE_FILE_GENERATED_MARKERS as _SOURCE_FILE_GENERATED_MARKERS,
)
from ralph.phases._commit_review_catalog import (
    UNSAFE_EXTENSIONS as _UNSAFE_EXTENSIONS,
)
from ralph.phases._commit_review_catalog import (
    UNSAFE_PATH_SEGMENTS as _UNSAFE_PATH_SEGMENTS,
)
from ralph.phases._commit_review_events import (
    CommitReviewApproved,
    CommitReviewEvent,
    CommitReviewGateFailed,
    CommitReviewLoopback,
    CommitReviewRejected,
)
from ralph.phases._commit_review_outcome import (
    build_commit_review_retry_hint,
    decide_commit_review_outcome,
)
from ralph.phases._commit_review_tripwires import (
    DEFAULT_BINARY_SIZE_LIMIT,
    DEFAULT_MAX_DELETED_FILES,
    DEFAULT_MAX_DELETED_FRACTION,
    Finding,
    TripwireReport,
    TripwireThresholds,
    evaluate_tripwires,
    resolve_immutable_tracked_count,
)
from ralph.phases._commit_review_verdict import (
    _rebind_verdict_to_sealed_tree,
    _tree_binding_events,
    _tree_binding_fault,
    _verdict_failure,
    artifact_digest,
    maybe_succeed_after_identity_bound,
    persist_unapplied_hint,
)
from ralph.phases.agent_commit_fold import fold_agent_commits
from ralph.phases.landed_revert_review import (
    proposal_reverted_landings,
    render_landed_revert_reason,
)
from ralph.phases.policy_churn_review import proposal_policy_churn, render_policy_churn_reason
from ralph.phases.required_artifacts import clear_validation_retry_hint
from ralph.pipeline.effects import Effect, InvokeAgentEffect, PreparePromptEffect
from ralph.pipeline.events import Event, PhaseFailureEvent, PipelineEvent
from ralph.policy.models._pipeline_policy import PipelinePolicy
from ralph.project_policy import added_lint_bypasses
from ralph.recovery.classifier import FailureCategory

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.mcp.artifacts.markdown._document import ParsedDocument
    from ralph.mcp.artifacts.markdown._parsed_section import ParsedSection
    from ralph.phases import PhaseContext

COMMIT_REVIEW_ARTIFACT_PATH = ".agent/artifacts/commit_review.md"
_IDENTITY_STATE_PATH = ".agent/tmp/commit_review_identity.json"
_COMMIT_REVIEW_CONTEXT_PATH = ".agent/tmp/commit_review_context.json"

_CREDENTIAL_WAY_OUT: Final[str] = (
    "Remove a real credential from the file, revoke it, and read it from the environment or "
    "a secret store. A test that needs a key-shaped value uses the example key from the AWS "
    "documentation, AKIAIOSFODNN7EXAMPLE, which is accepted. Untrack or ignore a file only "
    "if it exists to hold secrets. Keep a file that other files need."
)
_LARGE_BINARY_WAY_OUT: Final[str] = (
    "Make the binary smaller than the limit, or untrack or ignore it if it is generated."
)
_UNSAFE_CONTENT_WAYS_OUT: Final[dict[str, str]] = {
    "secret": _CREDENTIAL_WAY_OUT,
    "binary_size": _LARGE_BINARY_WAY_OUT,
}
_UNSAFE_SURVIVAL_CATEGORIES: Final[frozenset[str]] = frozenset(_UNSAFE_CONTENT_WAYS_OUT)

_TREE_SHA_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[0-9a-fA-F]{40}$")

_MAX_IDENTITY_FINGERPRINTS: Final[int] = 32


def _close_repo(repo: Repo | None) -> None:
    if repo is None:
        return
    from typing import cast

    from ralph._typed_attrs import attr_or_none, is_callable_obj

    close = attr_or_none(repo, "close")
    if is_callable_obj(close):
        cast("Callable[[], object]", close)()


def _path_exists_in_head(repo_root: Path, relative_path: str) -> bool:
    repo: Repo | None = None
    try:
        repo = Repo(repo_root, search_parent_directories=False)
        try:
            repo.git.cat_file("-e", f"HEAD:{relative_path}")
        except (GitError, OSError, RuntimeError, ValueError, KeyError):
            return False
        else:
            return True
    except InvalidGitRepositoryError:
        return False
    finally:
        _close_repo(repo)


def _is_generated_text_artifact(
    repo_root: Path,
    path: str,
    markers: frozenset[str] = _GENERATED_TEXT_MARKERS,
) -> bool:
    candidate = Path(path)
    name_tokens = {
        token
        for token in candidate.stem.lower().replace(".", "-").replace("_", "-").split("-")
        if token
    }
    parent_parts = {part.lower() for part in candidate.parts[:-1]}
    has_generated_signal = bool(name_tokens & markers) or bool(
        parent_parts & _GENERATED_TEXT_DIRECTORIES
    )
    if not has_generated_signal:
        return False
    return not _path_exists_in_head(repo_root, path)


def _is_safe_to_delete(repo_root: Path, path: str) -> bool:
    if is_agent_internal_path(path):
        return True
    candidate = Path(path)
    path_lower = path.lower()
    suffix = candidate.suffix.lower()
    if _is_protected_path(repo_root, candidate, path_lower):
        return False
    if candidate.is_absolute() or any(part == ".." for part in candidate.parts):
        return False
    if (repo_root / candidate).is_dir():
        return False
    return _is_deletable_housekeeping(repo_root, candidate, suffix)


def _is_protected_path(
    repo_root: Path,
    candidate: Path,
    path_lower: str,
) -> bool:
    if any(seg in path_lower for seg in _UNSAFE_PATH_SEGMENTS):
        return True
    if candidate.name in LOCKFILE_BASENAMES:
        return True
    if candidate.name.lower() in _PROTECTED_BASENAMES:
        return True
    return candidate.name in _HOUSEKEEPING_BASENAMES and _path_exists_in_head(
        repo_root, str(candidate)
    )


def _is_deletable_housekeeping(
    repo_root: Path,
    candidate: Path,
    suffix: str,
) -> bool:
    if candidate.name in _HOUSEKEEPING_BASENAMES:
        return not _path_exists_in_head(repo_root, str(candidate))
    if suffix in TEMPORARY_SUFFIXES:
        return not _path_exists_in_head(repo_root, str(candidate))
    if suffix in GENERATED_TEXT_EXTENSIONS:
        return _is_generated_text_artifact(repo_root, str(candidate))
    if _is_generated_text_artifact(
        repo_root, str(candidate), markers=_SOURCE_FILE_GENERATED_MARKERS
    ):
        return True
    return suffix not in _UNSAFE_EXTENSIONS and not _path_exists_in_head(repo_root, str(candidate))


def _attr_or(obj: object, name: str, default: object) -> object:
    try:
        value: object = object.__getattribute__(obj, name)
    except AttributeError:
        return default
    return value


def _resolve_run_id_and_iteration(
    ctx: PhaseContext,
    effect: Effect,
) -> tuple[str, str] | CommitReviewGateFailed:
    run_id_val: object = read_attr(ctx, "run_id", None)
    if not isinstance(run_id_val, str) or not run_id_val.strip():
        run_id_val = read_attr(effect, "run_id", None)
    if not isinstance(run_id_val, str) or not run_id_val.strip() or run_id_val.strip() == "run":
        return CommitReviewGateFailed(
            detail=(
                "commit review requires a durable per-run identity; "
                "the literal 'run' alias is refused"
            )
        )

    iteration_val: object = read_attr(effect, "iteration", None)
    if not isinstance(iteration_val, str) or not iteration_val:
        iteration_val = read_attr(ctx, "iteration", None)
    if not isinstance(iteration_val, str) or not iteration_val:
        iteration_val = "1"

    return run_id_val.strip(), str(iteration_val)


def _resolve_diff_base(repo_root: Path) -> str:
    repo: Repo | None = None
    try:
        repo = Repo(repo_root, search_parent_directories=False)
        repo.git.rev_parse("--verify", "HEAD")
    except (GitError, OSError, RuntimeError, ValueError, KeyError):
        return "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    else:
        return "HEAD"
    finally:
        _close_repo(repo)


def _resolve_policy_thresholds(
    ctx_or_policy: object,
    phase_name: str,
) -> tuple[TripwireThresholds, list[str] | None]:
    thresholds = TripwireThresholds()
    allowed_dirs: list[str] | None = None

    policy: object = read_attr(ctx_or_policy, "pipeline_policy", ctx_or_policy)
    if isinstance(policy, PipelinePolicy):
        cr_policy_obj = cast("object", getattr(policy, "commit_review", None))
        if cr_policy_obj is not None:
            max_del_obj = cast(
                "object", getattr(cr_policy_obj, "max_deleted_files", DEFAULT_MAX_DELETED_FILES)
            )
            max_frac_obj = cast(
                "object",
                getattr(cr_policy_obj, "max_deleted_fraction", DEFAULT_MAX_DELETED_FRACTION),
            )
            bin_size_obj = cast(
                "object", getattr(cr_policy_obj, "binary_size_limit", DEFAULT_BINARY_SIZE_LIMIT)
            )
            max_del = max_del_obj if isinstance(max_del_obj, int) else DEFAULT_MAX_DELETED_FILES
            max_frac = (
                max_frac_obj if isinstance(max_frac_obj, float) else DEFAULT_MAX_DELETED_FRACTION
            )
            bin_size = bin_size_obj if isinstance(bin_size_obj, int) else DEFAULT_BINARY_SIZE_LIMIT
            thresholds = TripwireThresholds(
                max_deleted_files=max_del,
                max_deleted_fraction=max_frac,
                binary_size_limit=bin_size,
            )
        phase_def = policy.phases.get(phase_name)
        if phase_def is not None:
            ad_obj = cast("object", getattr(phase_def, "allowed_directories", None))
            if isinstance(ad_obj, (list, tuple, set)):
                allowed_dirs = [str(d) for d in ad_obj]

    return thresholds, allowed_dirs


def _persist_commit_review_context_to_root(
    repo_root: Path,
    seal: Seal,
    soft_findings: tuple[Finding, ...],
    diff_entries: list[DiffEntry],
) -> None:
    payload = {
        "proposal_ref": seal.ref,
        "tree_sha": seal.tree_sha,
        "soft_tripwires": [
            {"category": f.category, "message": f.message, "path": f.path, "count": f.count}
            for f in soft_findings
        ],
        "diff_entries": [
            {
                "path": e.path,
                "status": e.status,
                "size": e.size,
                "is_binary": e.is_binary,
            }
            for e in diff_entries
        ],
    }
    try:
        from ralph.workspace.fs import FsWorkspace

        ws = FsWorkspace(repo_root)
        ws.write(_COMMIT_REVIEW_CONTEXT_PATH, json.dumps(payload, indent=2))
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.debug("Could not persist commit review context: {}", exc)


def _persist_commit_review_context(
    ctx: PhaseContext,
    seal: Seal,
    soft_findings: tuple[Finding, ...],
    diff_entries: list[DiffEntry],
) -> None:
    repo_root, _ = _resolve_workspace_root_safe(ctx)
    if repo_root is not None:
        _persist_commit_review_context_to_root(repo_root, seal, soft_findings, diff_entries)


@dataclass
class CommitReviewParsedArtifact:
    verdict: str | None
    tree_sha: str | None
    actions: list[CommitReviewAction] = field(default_factory=list)
    reason: str | None = None
    reason_items: list[str] = field(default_factory=list)


def _parse_action_line(text: str) -> CommitReviewAction | None:
    line = text.strip()
    if line.startswith(("-", "*")):
        line = line.lstrip("-* \t")
    if line.startswith("[") and "]" in line:
        line = line.split("]", 1)[1].strip()
    action, sep, value = line.partition(" | ")
    if not sep or not action or not value:
        return None
    action = action.strip()
    value = value.strip()
    if action == "delete_file":
        payload = {"action": action, "path": value}
    elif action in ("add_to_gitignore", "add_to_git_exclude"):
        payload = {"action": action, "pattern": value}
    else:
        return None
    try:
        return CommitReviewAction.model_validate(payload)
    except (OSError, RuntimeError, ValueError, KeyError):
        return None


def _read_commit_review_document(
    ctx: PhaseContext,
    phase_name: str,
) -> ParsedDocument | None:
    if not ctx.workspace.exists(COMMIT_REVIEW_ARTIFACT_PATH):
        logger.warning(
            "{}: missing commit_review artifact at {}",
            phase_name,
            COMMIT_REVIEW_ARTIFACT_PATH,
        )
        return None

    try:
        text = ctx.workspace.read(COMMIT_REVIEW_ARTIFACT_PATH)
        document, _ = parse_markdown_document(text)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("{}: failed to parse markdown artifact: {}", phase_name, exc)
        return None

    if document.frontmatter.get("type") != "commit_review":
        logger.warning(
            "{}: artifact frontmatter type {!r} is not 'commit_review'",
            phase_name,
            document.frontmatter.get("type"),
        )
        return None

    return document


def _parse_actions_section(
    actions_sec: ParsedSection | None,
    phase_name: str,
) -> list[CommitReviewAction] | None:
    if actions_sec is None:
        return []
    if any(line.text.strip() for line in actions_sec.lines):
        logger.warning(
            "{}: Actions section contains unparseable non-item lines",
            phase_name,
        )
        return None
    actions: list[CommitReviewAction] = []
    for item in actions_sec.items:
        act = _parse_action_line(item.text)
        if act is None:
            logger.warning(
                "{}: Actions section contains unparseable action line: {!r}",
                phase_name,
                item.text,
            )
            return None
        actions.append(act)
    return actions


def _load_commit_review_artifact(
    ctx: PhaseContext,
    phase_name: str,
) -> CommitReviewParsedArtifact | None:
    document = _read_commit_review_document(ctx, phase_name)
    if document is None:
        return None

    verdict_raw = document.frontmatter.get("verdict")
    tree_sha_raw = document.frontmatter.get("tree_sha")

    verdict: str | None = None
    if verdict_raw is not None:
        verdict_str = str(verdict_raw).strip()
        if verdict_str.lower() in ("approve", "reject") and verdict_str not in (
            "approve",
            "reject",
        ):
            logger.warning(
                "{}: commit_review artifact has invalid casing for verdict {!r} (must be lowercase 'approve' or 'reject')",
                phase_name,
                verdict_raw,
            )
            return None
        verdict = verdict_str

    tree_sha: str | None = None
    if tree_sha_raw is not None:
        tree_sha = str(tree_sha_raw).strip()

    actions = _parse_actions_section(document.section("Actions"), phase_name)
    if actions is None:
        return None

    reason_items: list[str] = []
    reason_sec = document.section("Reason")
    if reason_sec is not None:
        reason_items = [i.text.strip() for i in reason_sec.items if i.text.strip()]
        if not reason_items:
            reason_items = [
                re.sub(r"^-\s*(\[[^\]]+\]\s*)?", "", line.text).strip()
                for line in reason_sec.lines
                if line.text.strip()
            ]

    reason_str: str | None = "\n".join(reason_items) if reason_items else None

    is_tree_bound = tree_sha is not None and bool(_TREE_SHA_PATTERN.fullmatch(tree_sha))
    if (
        verdict == "reject"
        and is_tree_bound
        and (reason_sec is None or not reason_items or not reason_str)
    ):
        logger.warning(
            "{}: rejecting commit_review artifact requires a non-empty '## Reason' section",
            phase_name,
        )
        return None

    return CommitReviewParsedArtifact(
        verdict=verdict,
        tree_sha=tree_sha,
        actions=actions,
        reason=reason_str,
        reason_items=reason_items,
    )


def _apply_commit_review_report(
    repo_root: Path,
    commit_review: CommitReviewParsedArtifact | _CommitReviewLike,
) -> CommitReviewApplyReport:
    return apply_commit_review_actions(
        repo_root,
        commit_review,
        is_safe_to_delete=_is_safe_to_delete,
        append_to_gitignore=append_to_gitignore,
        add_to_git_exclude=add_to_git_exclude,
        delete_file_from_repo=delete_file_from_repo,
    )


def _apply_commit_review_actions(
    repo_root: Path,
    commit_review: CommitReviewParsedArtifact | _CommitReviewLike,
) -> tuple[list[str], list[str]]:
    report = _apply_commit_review_report(repo_root, commit_review)
    return report.declined_delete_paths, report.failed_delete_paths


def run_commit_review_stage1_preflight(
    repo_root: Path,
    run_id: str,
    iteration: str,
    pipeline_policy: object,
    phase_name: str,
    *,
    artifacts_policy: object | None = None,
) -> (
    tuple[Seal, list[DiffEntry], TripwireReport, str]
    | CommitReviewRejected
    | CommitReviewGateFailed
):
    try:
        ensure_git_initialized(str(repo_root))
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("ensure_git_initialized failed: {}", exc)

    try:
        untrack_engine_internal_files(repo_root, is_agent_internal_path)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("untrack_engine_internal_files failed: {}", exc)

    try:
        from ralph.config.bootstrap import auto_seed_default_gitignore

        auto_seed_default_gitignore(repo_root)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("auto_seed_default_gitignore failed: {}", exc)

    try:
        from ralph.config.bootstrap import auto_seed_default_git_exclude

        auto_seed_default_git_exclude(repo_root)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("auto_seed_default_git_exclude failed: {}", exc)

    fold_agent_commits(repo_root)
    try:
        from ralph.project_policy import pin_measurement_facts

        pin_measurement_facts(repo_root)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("measured-figure pin failed: {}", exc)

    try:
        seal = seal_pending(repo_root, run_id, iteration)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.error("{}: failed to seal proposal tree: {}", phase_name, exc)
        return CommitReviewGateFailed(detail=f"Failed to seal proposal tree: {exc}")

    base = _resolve_diff_base(repo_root)
    try:
        diff_entries = diff_tree(repo_root, seal.ref, base=base)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.error("{}: failed to compute diff-tree: {}", phase_name, exc)
        return CommitReviewGateFailed(detail=f"Failed to compute diff-tree: {exc}")

    tracked_count = resolve_immutable_tracked_count(diff_entries)
    if tracked_count is None:
        detail = (
            "Mass deletion check unavailable: the immutable base-tree membership could "
            "not be read, so the deleted-file fraction cannot be measured against a "
            "trustworthy denominator. This is an inability to MEASURE, not measured "
            "damage: the proposal is NOT rejected, the worktree and the proposal ref "
            "are preserved, and the gate fails so an operator can restore the "
            "evidence source."
        )
        logger.error("{}: {}", phase_name, detail)
        return CommitReviewGateFailed(detail=detail)

    thresholds, allowed_dirs = _resolve_policy_thresholds(pipeline_policy, phase_name)

    tripwire_entries = [
        e
        for e in diff_entries
        if not (
            e.path == ".agent" or e.path.startswith(".agent/") or is_agent_internal_path(e.path)
        )
    ]
    approved_deletions = _approved_deletions_for_run(
        repo_root,
        run_id,
        artifacts_policy,
    )
    tripwire_report = evaluate_tripwires(
        tripwire_entries,
        tracked_count,
        thresholds,
        allowed_dirs=allowed_dirs,
        approved_deletions=approved_deletions,
    )

    _persist_commit_review_context_to_root(repo_root, seal, tripwire_report.soft, diff_entries)

    if tripwire_report.has_hard_tripwires:
        reason = "; ".join(f.message for f in tripwire_report.hard)
        logger.warning("{}: Stage 1 hard tripwires triggered: {}", phase_name, reason)
        return CommitReviewRejected(reason=reason, ref=seal.ref, hard=True)

    return seal, diff_entries, tripwire_report, base


def _run_stage1(
    repo_root: Path,
    run_id: str,
    iteration: str,
    ctx: PhaseContext,
    phase_name: str,
) -> tuple[Seal, list[DiffEntry], TripwireReport, str] | list[Event | CommitReviewEvent]:
    res = run_commit_review_stage1_preflight(
        repo_root,
        run_id,
        iteration,
        ctx.pipeline_policy,
        phase_name,
        artifacts_policy=ctx.artifacts_policy,
    )
    if isinstance(res, (CommitReviewRejected, CommitReviewGateFailed)):
        return [res]
    return res


def _handle_actions_and_reseal(
    repo_root: Path,
    artifact: CommitReviewParsedArtifact,
    seal: Seal,
    diff_entries: list[DiffEntry],
    run_id: str,
    iteration: str,
    base: str,
    phase_name: str,
    ctx: PhaseContext,
) -> tuple[Seal, list[DiffEntry]] | list[Event | CommitReviewEvent]:
    if not artifact.actions:
        return seal, diff_entries

    try:
        report = _apply_commit_review_report(repo_root, artifact)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        _consume_commit_review_artifact(ctx)
        return [CommitReviewGateFailed(detail=f"Failed to apply commit review actions: {exc}")]

    persist_unapplied_hint(ctx, phase_name, report)

    loopback = decide_commit_review_outcome(phase_name, report)
    if loopback is not None:
        _consume_commit_review_artifact(ctx)
        return [loopback]

    if report.applied_count > 0:
        try:
            seal = seal_pending(repo_root, run_id, iteration)
            diff_entries = diff_tree(repo_root, seal.ref, base=base)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            _consume_commit_review_artifact(ctx)
            return [CommitReviewGateFailed(detail=f"Failed to reseal proposal tree: {exc}")]

    return seal, diff_entries


def _surviving_unsafe_findings(
    diff_entries: list[DiffEntry],
    phase_name: str,
    ctx: PhaseContext,
) -> tuple[Finding, ...]:
    thresholds, allowed_dirs = _resolve_policy_thresholds(ctx.pipeline_policy, phase_name)
    entries = [
        entry
        for entry in diff_entries
        if not (
            entry.path == ".agent"
            or entry.path.startswith(".agent/")
            or is_agent_internal_path(entry.path)
        )
    ]
    tracked_count = resolve_immutable_tracked_count(entries) or 0
    report = evaluate_tripwires(
        entries,
        tracked_count,
        thresholds,
        allowed_dirs=allowed_dirs,
    )
    return tuple(
        finding for finding in report.soft if finding.category in _UNSAFE_SURVIVAL_CATEGORIES
    )


def surviving_unsafe_reason(findings: tuple[Finding, ...]) -> str:
    rendered = []
    for finding in findings:
        location = finding.path or "<unknown path>"
        count = f" (count {finding.count})" if finding.count is not None else ""
        rendered.append(f"{finding.category} at {location!r}{count}: {finding.message}")
    ways_out = " ".join(
        _UNSAFE_CONTENT_WAYS_OUT[category]
        for category in sorted({finding.category for finding in findings})
    )
    return (
        f"Unsafe content survived the commit-review edit step: {len(findings)} finding(s) "
        f"remain in the sealed proposal ({'; '.join(rendered)}). The proposal is rejected on "
        f"the engine's own evidence. {ways_out}"
    )


def _proposal_lint_bypasses(repo_root: Path, base: str, seal: Seal) -> tuple[str, ...]:
    result = run_git(
        (
            "-c",
            "core.quotePath=false",
            "diff",
            "-U0",
            "--no-color",
            "--no-ext-diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            base,
            seal.tree_sha,
        ),
        cwd=repo_root,
        label="commit-review:lint-bypass-diff",
    )
    if result.returncode != 0:
        return ()

    def reader(tree: str) -> Callable[[str], str | None]:
        def read(path: str) -> str | None:
            shown = run_git(
                ("show", f"{tree}:{path}"), cwd=repo_root, label="commit-review:lint-bypass-file"
            )
            return shown.stdout if shown.returncode == 0 else None

        return read

    return tuple(added_lint_bypasses(result.stdout, reader(base), reader(seal.tree_sha)))


_SHOWN_BYPASSES = 10


def _render_lint_bypass_reason(bypasses: tuple[str, ...]) -> str:
    shown = "; ".join(bypasses[:_SHOWN_BYPASSES])
    more = len(bypasses) - _SHOWN_BYPASSES
    suffix = f"; and {more} more" if more > 0 else ""
    return (
        f"The proposal adds {len(bypasses)} lint or type-check bypass(es): {shown}{suffix}. "
        "Inline suppressions are forbidden, and a lint or type-check rule is disabled, "
        "narrowed, or suppressed only for code the project does not own and cannot change, "
        "generated code, or the narrow boundary to a foreign API with no type information "
        "(FFI). Remove each bypass and fix the code the rule reports; never lower a rule, "
        "raise a threshold, or add an exclusion to make a check pass."
    )


def _engine_rejection_reason(
    diff_entries: list[DiffEntry],
    phase_name: str,
    ctx: PhaseContext,
    bypasses: tuple[str, ...],
    churn: tuple[str, ...] = (),
    reverts: tuple[str, ...] = (),
) -> str | None:
    surviving = _surviving_unsafe_findings(diff_entries, phase_name, ctx)
    reasons = (
        surviving_unsafe_reason(surviving) if surviving else "",
        _render_lint_bypass_reason(bypasses) if bypasses else "",
        render_policy_churn_reason(churn) if churn else "",
        render_landed_revert_reason(reverts) if reverts else "",
    )
    return "\n\n".join(reason for reason in reasons if reason) or None


def _evaluate_verdict(
    artifact: CommitReviewParsedArtifact,
    seal: Seal,
    diff_entries: list[DiffEntry],
    phase_name: str,
    ctx: PhaseContext,
    *,
    bypasses: tuple[str, ...] = (),
    churn: tuple[str, ...] = (),
    reverts: tuple[str, ...] = (),
) -> list[Event | CommitReviewEvent]:
    verdict_failure = _verdict_failure(artifact)
    if verdict_failure is not None:
        return [verdict_failure]

    if artifact.tree_sha != seal.tree_sha:
        return [
            CommitReviewGateFailed(
                detail=(
                    f"Verdict tree SHA {artifact.tree_sha!r} does not match the sealed "
                    f"proposal tree SHA {seal.tree_sha!r}; refusing to decide an "
                    "unbound verdict"
                )
            )
        ]

    verdict = artifact.verdict
    if verdict == "reject":
        if not verify_reject_citations(artifact.reason, diff_entries):
            logger.warning(
                "{}: reject citations could not be verified against pending diff: {!r}",
                phase_name,
                artifact.reason,
            )
            return [
                CommitReviewGateFailed(
                    detail=f"Reject citations could not be verified against pending diff: {artifact.reason!r}"
                )
            ]
        return [CommitReviewRejected(reason=artifact.reason or "", ref=seal.ref, hard=False)]

    engine_reason = _engine_rejection_reason(
        diff_entries, phase_name, ctx, bypasses, churn, reverts
    )
    if engine_reason is not None:
        logger.warning("{}: {}", phase_name, engine_reason)
        return [
            CommitReviewRejected(
                reason=engine_reason, ref=seal.ref, hard=True, fixable_in_place=True
            )
        ]

    clear_validation_retry_hint(ctx.workspace, phase_name, pipeline_policy=ctx.pipeline_policy)
    return [CommitReviewApproved(tree_sha=seal.tree_sha, base_sha=seal.base_sha)]


def _resolve_workspace_root_safe(ctx: PhaseContext) -> tuple[Path | None, str]:
    try:
        repo_root_str = ctx.workspace.absolute_path(".")
        return Path(repo_root_str), ""
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        return None, str(exc)


def _stage2_process_artifact(
    repo_root: Path,
    artifact: CommitReviewParsedArtifact,
    seal: Seal,
    diff_entries: list[DiffEntry],
    run_id: str,
    iteration: str,
    base: str,
    phase_name: str,
    ctx: PhaseContext,
) -> list[Event | CommitReviewEvent]:
    verdict_failure = _verdict_failure(artifact)
    if verdict_failure is not None:
        return [verdict_failure]

    binding_fault = _tree_binding_fault(artifact, seal)
    if binding_fault is not None:
        _consume_commit_review_artifact(ctx)
        return _tree_binding_events(ctx, phase_name, binding_fault, artifact, seal)

    action_res = _handle_actions_and_reseal(
        repo_root, artifact, seal, diff_entries, run_id, iteration, base, phase_name, ctx
    )
    if isinstance(action_res, list):
        return action_res
    seal, diff_entries = action_res

    _consume_commit_review_artifact(ctx)
    rebound = _rebind_verdict_to_sealed_tree(artifact, seal)
    bypasses = _proposal_lint_bypasses(repo_root, base, seal)
    churn = proposal_policy_churn(repo_root, base, seal.tree_sha)
    reverts = proposal_reverted_landings(
        repo_root, base, seal.tree_sha, [entry.path for entry in diff_entries]
    )
    return _evaluate_verdict(
        rebound,
        seal,
        diff_entries,
        phase_name,
        ctx,
        bypasses=bypasses,
        churn=churn,
        reverts=reverts,
    )


def handle_commit_review_phase(
    effect: Effect,
    ctx: PhaseContext,
) -> list[Event | CommitReviewEvent]:
    if isinstance(effect, PreparePromptEffect):
        return [PipelineEvent.PROMPT_PREPARED]
    if not isinstance(effect, InvokeAgentEffect):
        return []

    phase_name = effect.phase
    repo_root, root_err = _resolve_workspace_root_safe(ctx)
    if repo_root is None:
        return maybe_succeed_after_identity_bound(
            ctx,
            phase_name,
            fingerprint="workspace-root",
            events=[
                PhaseFailureEvent(
                    phase=phase_name,
                    reason=f"Failed to resolve workspace root: {root_err}",
                    recoverable=True,
                    retry_in_session=True,
                    failure_category=FailureCategory.ARTIFACT_VALIDATION,
                )
            ],
        )

    try:
        ensure_git_initialized(str(repo_root))
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("ensure_git_initialized failed: {}", exc)

    try:
        untrack_engine_internal_files(repo_root, is_agent_internal_path)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("untrack_engine_internal_files failed: {}", exc)

    try:
        from ralph.config.bootstrap import auto_seed_default_gitignore

        auto_seed_default_gitignore(repo_root)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("auto_seed_default_gitignore failed: {}", exc)

    try:
        from ralph.config.bootstrap import auto_seed_default_git_exclude

        auto_seed_default_git_exclude(repo_root)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("auto_seed_default_git_exclude failed: {}", exc)

    resolved = _resolve_run_id_and_iteration(ctx, effect)
    if isinstance(resolved, CommitReviewGateFailed):
        stage1_res: (
            tuple[Seal, list[DiffEntry], TripwireReport, str] | list[Event | CommitReviewEvent]
        ) = [resolved]
    else:
        run_id, iteration = resolved
        stage1_res = _run_stage1(repo_root, run_id, iteration, ctx, phase_name)
    if isinstance(stage1_res, list):
        return stage1_res
    seal, diff_entries, tripwire_report, base = stage1_res

    _persist_commit_review_context(ctx, seal, tripwire_report.soft, diff_entries)

    artifact_fingerprint = artifact_digest(ctx, COMMIT_REVIEW_ARTIFACT_PATH)
    artifact = _load_commit_review_artifact(ctx, phase_name)
    if artifact is None:
        return maybe_succeed_after_identity_bound(
            ctx,
            phase_name,
            fingerprint=f"missing-or-invalid:{artifact_fingerprint}",
            events=[
                PhaseFailureEvent(
                    phase=phase_name,
                    reason=f"Missing or invalid commit_review artifact at {COMMIT_REVIEW_ARTIFACT_PATH}",
                    recoverable=True,
                    retry_in_session=True,
                    failure_category=FailureCategory.ARTIFACT_VALIDATION,
                )
            ],
        )

    return _stage2_process_artifact(
        repo_root, artifact, seal, diff_entries, run_id, iteration, base, phase_name, ctx
    )


def _consume_commit_review_artifact(ctx: PhaseContext) -> None:
    try:
        if ctx.workspace.exists(COMMIT_REVIEW_ARTIFACT_PATH):
            ctx.workspace.delete(COMMIT_REVIEW_ARTIFACT_PATH)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("Failed to consume commit-review leftover artifact: {}", exc)


__all__ = [
    "COMMIT_REVIEW_ARTIFACT_PATH",
    "CommitReviewApplyReport",
    "CommitReviewApproved",
    "CommitReviewGateFailed",
    "CommitReviewLoopback",
    "CommitReviewRejected",
    "DiffEntry",
    "TripwireReport",
    "TripwireThresholds",
    "apply_commit_review_actions",
    "build_commit_review_retry_hint",
    "evaluate_tripwires",
    "handle_commit_review_phase",
    "is_agent_internal_path",
    "run_commit_review_stage1_preflight",
    "surviving_unsafe_reason",
    "verify_reject_citations",
]
