from __future__ import annotations

import re
from dataclasses import dataclass
from re import Pattern
from typing import TYPE_CHECKING

from ralph.mcp.artifacts.development_result import normalize_development_result_content
from ralph.mcp.artifacts.typed_artifacts import (
    normalize_fix_result_content,
    normalize_issues_content,
)
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_PLACEHOLDER
from ralph.mcp.tools.names import (
    DISCARD_MD_DRAFT_TOOL,
    EDIT_MD_ARTIFACT_TOOL,
    SUBMIT_MD_ARTIFACT_TOOL,
)
from ralph.policy.models import PipelinePolicy
from ralph.prompts.payload_refs import sanitize_surrogates
from ralph.recovery.retry_prompt import (
    VALIDATION_FAILURE_BANNER,
    build_retry_error_block,
    build_validation_retry_footer,
    failure_fingerprint,
    premise_check_line,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.mcp.artifacts.markdown import Diagnostic
    from ralph.policy.models import ArtifactsPolicy
    from ralph.workspace.protocol import Workspace


_ARTIFACT_TYPE_NORMALIZERS: dict[str, Callable[[dict[str, object]], dict[str, object]]] = {
    "development_result": normalize_development_result_content,
    "fix_result": normalize_fix_result_content,
    "issues": normalize_issues_content,
}


@dataclass(frozen=True)
class RequiredArtifact:
    phase: str
    artifact_type: str
    artifact_path: str
    markdown_path: str | None
    normalizer: Callable[[dict[str, object]], dict[str, object]] | None
    artifact_required: bool = True


def build_required_artifacts(
    artifacts_policy: ArtifactsPolicy,
) -> dict[str, RequiredArtifact]:
    result: dict[str, RequiredArtifact] = {}
    for contract in artifacts_policy.artifacts.values():
        drain = str(contract.drain)
        artifact_type = contract.artifact_type
        artifact_path = f".agent/artifacts/{artifact_type}.md"
        markdown_path = contract.markdown_summary_path
        normalizer = _ARTIFACT_TYPE_NORMALIZERS.get(artifact_type)

        result[drain] = RequiredArtifact(
            phase=drain,
            artifact_type=artifact_type,
            artifact_path=artifact_path,
            markdown_path=markdown_path,
            normalizer=normalizer,
            artifact_required=True,
        )
    return result


def resolve_required_artifact(
    artifacts_policy: ArtifactsPolicy,
    *,
    drain: str,
) -> RequiredArtifact | None:
    try:
        registry = build_required_artifacts(artifacts_policy)
        return registry.get(drain)
    except AttributeError:
        return None


def resolve_planning_artifact_type(artifacts_policy: ArtifactsPolicy) -> str | None:
    required = resolve_required_artifact(artifacts_policy, drain="planning")
    if required is None or required.artifact_type != "plan":
        return None
    return required.artifact_type


def resolve_phase_required_artifact(
    pipeline_policy: PipelinePolicy,
    artifacts_policy: ArtifactsPolicy,
    *,
    phase: str,
    drain: str | None = None,
) -> RequiredArtifact | None:
    phase_def = pipeline_policy.phases.get(phase)
    effective_drain = drain or (phase_def.drain if phase_def is not None else phase)
    ra = resolve_required_artifact(artifacts_policy, drain=effective_drain)
    if ra is None:
        return None
    required = phase_def.artifact_required if phase_def is not None else True
    return RequiredArtifact(
        phase=phase,
        artifact_type=ra.artifact_type,
        artifact_path=ra.artifact_path,
        markdown_path=ra.markdown_path,
        normalizer=ra.normalizer,
        artifact_required=required,
    )


def retry_hint_path(phase: str, *, pipeline_policy: object | None = None) -> str:
    phase_def = (
        pipeline_policy.phases.get(phase) if isinstance(pipeline_policy, PipelinePolicy) else None
    )
    drain = phase_def.drain if phase_def is not None else phase
    return f".agent/tmp/last_retry_error_{drain}.txt"


def retry_fingerprint_path(phase: str, *, pipeline_policy: object | None = None) -> str:
    phase_def = (
        pipeline_policy.phases.get(phase) if isinstance(pipeline_policy, PipelinePolicy) else None
    )
    drain = phase_def.drain if phase_def is not None else phase
    return f".agent/tmp/last_retry_fingerprint_{drain}.txt"


def retry_fingerprint_path_for_hint(hint_path: str) -> str:
    head, separator, name = hint_path.rpartition("/")
    if not name.startswith("last_retry_error_") or not name.endswith(".txt"):
        return hint_path
    companion = name.replace("last_retry_error_", "last_retry_fingerprint_")
    return f"{head}{separator}{companion}" if separator else companion


def read_validation_retry_hint(
    workspace_root: Path,
    drain: str,
    *,
    worker_namespace: Path | None = None,
) -> str:
    hint_path = (
        worker_namespace / "tmp" / f"last_retry_error_{drain}.txt"
        if worker_namespace is not None
        else workspace_root / retry_hint_path(drain)
    )
    try:
        return hint_path.read_text(encoding="utf-8") if hint_path.is_file() else ""
    except OSError:
        return ""


def clear_validation_retry_hint(
    workspace: Workspace,
    phase: str,
    *,
    pipeline_policy: PipelinePolicy | None = None,
    hint_path_override: str | None = None,
) -> None:
    hint_path = hint_path_override or retry_hint_path(phase, pipeline_policy=pipeline_policy)
    legacy_path = retry_hint_path(phase)
    fingerprint_path = retry_fingerprint_path(phase, pipeline_policy=pipeline_policy)
    legacy_fingerprint_path = retry_fingerprint_path(phase)
    derived_fingerprint_path = retry_fingerprint_path_for_hint(hint_path)
    try:
        if workspace.exists(hint_path):
            workspace.remove(hint_path)
        if legacy_path != hint_path and workspace.exists(legacy_path):
            workspace.remove(legacy_path)
        for candidate in (
            fingerprint_path,
            legacy_fingerprint_path,
            derived_fingerprint_path,
        ):
            if workspace.exists(candidate):
                workspace.remove(candidate)
    except (OSError, RuntimeError, ValueError, KeyError):
        return


_VALIDATION_RETRY_BODY_CAP = 4_096
_VALIDATION_RETRY_HISTORY_CAP = 16_384
_MINIMUM_VALIDATION_RETRY_ATTEMPTS = 2


def validation_corrective_action(
    artifact_type: str,
    diagnostics: list[Diagnostic],
    *,
    tool_name_prefix: str = TOOL_NAME_PREFIX_PLACEHOLDER,
) -> str:
    edit_tool = EDIT_MD_ARTIFACT_TOOL.with_prefix(tool_name_prefix=tool_name_prefix)
    if artifact_type == "commit_message":
        return (
            "Rewrite the commit message itself (subject and body) so it satisfies "
            f"the diagnostics above, then resubmit it with {edit_tool}. "
            "Do not change code to make the message fit, and do not resubmit the "
            "same message unchanged."
        )
    if artifact_type == "development_result" and any(
        d.severity == "error"
        and d.message
        and ("status must be one of" in d.message or "frontmatter" in d.message)
        for d in diagnostics
    ):
        return (
            "The development_result body is free-form; the validator only checks "
            "the closed-vocabulary ``status`` (completed | partial | failed) and "
            "the ``type`` field. Fix the frontmatter the diagnostics name and "
            "resubmit the document. Do not invent proof sections or dispositions; "
            "those are read by the next agent, not validated here."
        )
    return (
        "The submitted document remains staged as the retained draft. Repair it in "
        f"place with {edit_tool}, which resubmits automatically once valid. "
        "Fix the underlying document issue before resubmitting."
    )


def validation_retry_fingerprint(artifact_type: str, diagnostics: list[Diagnostic]) -> str:
    signature = "\n".join(
        f"{diagnostic.rule_id}|{diagnostic.section or ''}|{diagnostic.message}"
        for diagnostic in diagnostics
        if diagnostic.severity == "error"
    )
    return failure_fingerprint(artifact_type, signature)


def build_validation_retry_hint(
    artifact_type: str,
    diagnostics: list[Diagnostic],
    *,
    prior_hint: str = "",
) -> str:
    lines = [
        "PREVIOUS ATTEMPT FAILED: artifact validation rejected the retained draft.",
        f"Artifact type: {artifact_type}",
        "Validator diagnostics:",
    ]
    for diagnostic in diagnostics:
        if diagnostic.severity != "error":
            continue
        section = diagnostic.section or "frontmatter/document"
        lines.append(
            f"- {diagnostic.rule_id} at line {diagnostic.line}, section {section}: "
            f"{diagnostic.message}"
        )
    lines.extend(
        [
            "",
            validation_corrective_action(artifact_type, diagnostics),
            "Do not blindly resubmit identical content. "
            "Do not restart the task from scratch or discard prior work.",
        ]
    )
    current_attempt = "\n".join(lines)
    prior_attempts = _validation_retry_attempts(prior_hint)
    attempts = [*prior_attempts, current_attempt]
    premise = premise_check_line(
        failure_fingerprint(current_attempt),
        failure_fingerprint(prior_attempts[-1]) if prior_attempts else "",
    )
    numbered_attempts = [
        _number_validation_retry_attempt(attempt, index)
        for index, attempt in enumerate(attempts, start=1)
    ]
    bounded_attempts = _bound_validation_retry_attempts(numbered_attempts)
    blocks = [VALIDATION_FAILURE_BANNER]
    if len(attempts) > 1:
        blocks.append(
            f"THIS VALIDATION HAS FAILED {len(attempts)} TIMES - FIX THE UNDERLYING ISSUE, "
            "DO NOT RESUBMIT UNCHANGED"
        )
    if premise:
        blocks.append(premise)
    blocks.append("\n\n".join(bounded_attempts))
    blocks.append(build_validation_retry_footer())
    return sanitize_surrogates("\n\n".join(blocks))


def _validation_retry_attempts(hint: str) -> list[str]:
    region = _validation_retry_attempt_region(hint)
    marker = "PREVIOUS ATTEMPT FAILED: artifact validation rejected the retained draft."
    attempt_pattern: Pattern[str] = re.compile(
        rf"ATTEMPT \d+\n({re.escape(marker)}.*?)(?=\n\nATTEMPT \d+\n|\Z)",
        flags=re.DOTALL,
    )
    numbered_attempts: list[str] = [match.group(1) for match in attempt_pattern.finditer(region)]
    if numbered_attempts:
        return [attempt.strip() for attempt in numbered_attempts]
    return [f"{marker}{attempt.strip()}" for attempt in region.split(marker)[1:] if attempt.strip()]


def _validation_retry_attempt_region(hint: str) -> str:
    region = hint.rstrip()
    footer_index = region.rfind(build_validation_retry_footer())
    return region if footer_index < 0 else region[:footer_index]


def _number_validation_retry_attempt(attempt: str, index: int) -> str:
    marker = "PREVIOUS ATTEMPT FAILED: artifact validation rejected the retained draft."
    return f"ATTEMPT {index}\n{marker}{attempt.removeprefix(marker)}"


def _bound_validation_retry_attempts(attempts: list[str]) -> list[str]:
    if len(attempts) < _MINIMUM_VALIDATION_RETRY_ATTEMPTS:
        return attempts
    newest = attempts[-1]
    old_attempts = attempts[:-1]
    headlines = [_validation_retry_headline(attempt) for attempt in old_attempts]
    remaining_body_budget = max(
        0,
        _VALIDATION_RETRY_HISTORY_CAP - len(newest) - sum(len(headline) for headline in headlines),
    )
    body_budget = min(_VALIDATION_RETRY_BODY_CAP, remaining_body_budget // len(old_attempts))
    return [
        _bound_validation_retry_attempt(headline, attempt, body_budget)
        for headline, attempt in zip(headlines, old_attempts, strict=True)
    ] + [newest]


def _validation_retry_headline(attempt: str) -> str:
    lines = attempt.splitlines()
    return "\n".join(lines[:5])


def _bound_validation_retry_attempt(headline: str, attempt: str, body_budget: int) -> str:
    body = attempt.removeprefix(headline).lstrip("\n")
    if len(body) <= body_budget:
        return attempt
    return f"{headline}\n{body[:body_budget].rstrip()}\n[older attempt body truncated]"


def retry_hint_fingerprint(
    phase: str,
    detail: str,
    *,
    registry: dict[str, RequiredArtifact] | None = None,
) -> str:
    ra = registry.get(phase) if registry is not None else None
    if ra is None:
        summary = "the required artifact was not submitted before completion was declared"
    else:
        summary = (
            f"required artifact '{ra.artifact_type}' at '{ra.artifact_path}' "
            "was not submitted or was invalid"
        )
    return failure_fingerprint(summary, detail)


def build_retry_hint(
    phase: str,
    detail: str,
    *,
    registry: dict[str, RequiredArtifact] | None = None,
    prior_output: list[str] | None = None,
    submit_tool_name: str | None = None,
    example_payload: str | None = None,
    unsubmitted_draft: bool = False,
    validation: bool = False,
) -> str:
    ra = registry.get(phase) if registry is not None else None
    if ra is None:
        failure_summary = "the required artifact was not submitted before completion was declared"
        artifact_type, artifact_path = "the required artifact", None
    else:
        failure_summary = (
            f"required artifact '{ra.artifact_type}' at '{ra.artifact_path}' "
            "was not submitted or was invalid"
        )
        artifact_type, artifact_path = ra.artifact_type, ra.artifact_path
    block = build_retry_error_block(
        failure_summary=failure_summary,
        detail=detail,
        validation=validation,
    )

    lines = [block, "", "Submit the artifact now. Do not restart the task from scratch."]
    if unsubmitted_draft:
        lines.append(
            "Your staged draft contains content that was never submitted. Resubmit it with "
            f"{TOOL_NAME_PREFIX_PLACEHOLDER}{EDIT_MD_ARTIFACT_TOOL} (it submits when valid), "
            "or deliberately abandon it with "
            f"{TOOL_NAME_PREFIX_PLACEHOLDER}{DISCARD_MD_DRAFT_TOOL} before declaring completion."
        )
    tool = submit_tool_name or "the submit-artifact MCP tool"
    if artifact_path is not None and artifact_path.endswith(".md"):
        legacy_path = f"{artifact_path[:-3]}.json"
        lines.append(
            f"Legacy JSON at '{legacy_path}' is not accepted as '{artifact_type}'. "
            f"Resubmit the artifact as Markdown at '{artifact_path}' with "
            f"{TOOL_NAME_PREFIX_PLACEHOLDER}{SUBMIT_MD_ARTIFACT_TOOL}. "
            "Do not author or resubmit JSON."
        )
    lines.append(
        f'Call {tool} with artifact_type="{artifact_type}" and put the complete markdown document in '
        "the content field."
    )
    if example_payload:
        lines.append(f"Example MCP arguments: {example_payload}")
    if artifact_path is not None:
        fallback_path = f".agent/tmp/{artifact_type}.md"
        lines.append(
            "If the submit tool is unavailable, write the complete markdown document to "
            f"{fallback_path}."
        )
    if prior_output:
        echoed = "\n".join(prior_output[-12:])
        lines.append("Your prior analysis (submit it, do not redo it):")
        lines.append(echoed)
    return sanitize_surrogates("\n".join(lines))


def build_missing_input_hint(phase: str, upstream_phase: str, artifact_path: str) -> str:
    return (
        f"PIPELINE INPUT MISSING: The '{upstream_phase}' phase did not produce the "
        f"required artifact at '{artifact_path}'. This artifact is a required input "
        f"for the '{phase}' phase and must be present before '{phase}' can proceed. "
        f"The upstream handoff from '{upstream_phase}' must be completed first."
    )


__all__ = [
    "RequiredArtifact",
    "build_missing_input_hint",
    "build_required_artifacts",
    "build_retry_hint",
    "build_validation_retry_hint",
    "resolve_phase_required_artifact",
    "resolve_planning_artifact_type",
    "resolve_required_artifact",
    "retry_fingerprint_path",
    "retry_fingerprint_path_for_hint",
    "retry_hint_fingerprint",
    "retry_hint_path",
    "validation_retry_fingerprint",
]
