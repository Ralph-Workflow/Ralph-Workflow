from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, cast

from loguru import logger

from ralph._typed_attrs import read_attr
from ralph.mcp.artifacts.canonical_submit import submit_artifact_canonical
from ralph.mcp.artifacts.markdown import Diagnostic, parse_and_validate, parse_markdown_document
from ralph.mcp.artifacts.markdown.registry import get_spec
from ralph.mcp.artifacts.markdown.specs._plan_steps import step_number_map
from ralph.mcp.artifacts.markdown.specs.design_verdict import active_run_diagnostics
from ralph.mcp.artifacts.md_draft_io import (
    delete_md_draft,
    is_md_draft_seeded,
    load_md_draft,
    load_md_draft_revision,
    md_draft_character_cap,
    md_draft_path,
    save_md_draft,
)
from ralph.mcp.tools._flag_param import flag_param
from ralph.mcp.tools._md_artifact_payload import (
    diagnostic_payloads as _diagnostic_payloads,
)
from ralph.mcp.tools._md_artifact_payload import (
    severity_counts as _severity_counts,
)
from ralph.mcp.tools._md_artifact_validation_logging import (
    log_validation_rejection as _log_validation_rejection,
)
from ralph.mcp.tools._text_param import optional_text_param
from ralph.mcp.tools._validation_retry_hints import (
    clear_validation_retry_hint as _clear_validation_retry_hint,
)
from ralph.mcp.tools._validation_retry_hints import (
    persist_validation_retry_hint as _persist_validation_retry_hint,
)
from ralph.mcp.tools.artifact import (
    DEFAULT_ARTIFACT_HANDLER_DEPS,
    ArtifactHandlerDeps,
    _resolve_artifact_dir,
    _resolve_history_enabled,
    _session_drain,
    _session_run_id,
    _workspace_root,
)
from ralph.mcp.tools.client_tool_names import (
    connected_client_prefix,
    name_tools_for_connected_client,
)
from ralph.mcp.tools.commit_normalization import normalize_commit_submission
from ralph.mcp.tools.coordination import (
    ARTIFACT_PLAN_WRITE_CAPABILITY,
    ARTIFACT_SUBMIT_CAPABILITY,
    CoordinationSessionLike,
    InvalidParamsError,
    ToolContent,
    ToolResult,
    WorkspaceLike,
    require_capability,
)
from ralph.mcp.tools.names import (
    EDIT_MD_ARTIFACT_TOOL,
    FINALIZE_MD_ARTIFACT_TOOL,
    GET_MD_DRAFT_TOOL,
    SUBMIT_MD_ARTIFACT_TOOL,
)
from ralph.mcp.tools.text_edits import (
    RejectedTextEdits,
    apply_text_edits,
    diff_that_arrives_whole,
    parse_text_edits,
    sha256_text,
)
from ralph.phases.required_artifacts import validation_corrective_action
from ralph.recovery.retry_prompt import build_validation_retry_footer
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from ralph.mcp.tools.text_edits import TextEdit
_PLAN_READ_CAPABILITY = "artifact.plan_read"
REPAIR_HINT: str = (
    f"The submitted document is staged as this artifact's draft. Repair it in place with "
    f"`{EDIT_MD_ARTIFACT_TOOL}` (oldText/newText edits) instead of resending the whole "
    f"document; it resubmits the artifact automatically as soon as the edited draft "
    f"validates, so no separate `{FINALIZE_MD_ARTIFACT_TOOL}` call is needed. Read the draft "
    f"back with `{GET_MD_DRAFT_TOOL}` when you need to see its current text; if that reply "
    f"comes back cut, read the file at `draft_path` in parts."
)
CHECK_ONLY_HINT: str = (
    f"This was only a check: nothing was submitted and this text was not saved as a draft. "
    f"Submit it with `{SUBMIT_MD_ARTIFACT_TOOL}` and the whole document. If that call rejects it, "
    f"the text is kept as a draft that `{EDIT_MD_ARTIFACT_TOOL}` repairs in place. If this text "
    f"is already staged as the draft, `{FINALIZE_MD_ARTIFACT_TOOL}` submits it."
)
_REPLY_LIMIT = 3_600
_SHORTEST_DIFF = 400


def handle_verify_md_artifact(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    params: dict[str, object],
) -> ToolResult:
    require_capability(session, _PLAN_READ_CAPABILITY, "Markdown artifact verification")
    artifact_type, content = _params(params)
    parsed_content, diagnostics = _parse_artifact(artifact_type, content)
    diagnostics.extend(
        _current_context_diagnostics(workspace, artifact_type, parsed_content, content)
    )
    diagnostics.extend(
        _planning_finding_target_diagnostics(session, workspace, artifact_type, content, None)
    )
    payload = _validation_payload(artifact_type, diagnostics)
    payload["submitted"] = False
    payload["repair_hint"] = name_tools_for_connected_client(CHECK_ONLY_HINT)
    return ToolResult(
        content=[ToolContent.json_content(payload)], is_error=not bool(payload["valid"])
    )


def handle_submit_md_artifact(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    params: dict[str, object],
    *,
    deps: ArtifactHandlerDeps | None = None,
) -> ToolResult:
    require_capability(session, ARTIFACT_SUBMIT_CAPABILITY, "Markdown artifact submission")
    artifact_type, content = _params(params)
    _require_artifact_write_capability(session, artifact_type)
    unstageable = _unstageable_plan_result(artifact_type, content)
    if unstageable is not None:
        return unstageable
    _write_draft(session, workspace, artifact_type, content, deps)
    content, normalization_audit = _normalize_submission(
        session, workspace, artifact_type, content, deps
    )
    parsed_content, diagnostics = _parse_artifact(artifact_type, content)
    diagnostics.extend(
        _current_context_diagnostics(workspace, artifact_type, parsed_content, content)
    )
    diagnostics.extend(
        _planning_finding_target_diagnostics(session, workspace, artifact_type, content, deps)
    )
    result = _validation_result(artifact_type, diagnostics)
    if result.is_error:
        _log_validation_rejection(artifact_type, diagnostics)
        _persist_validation_retry_hint(session, workspace, artifact_type, diagnostics, deps)
        return result
    _submit_canonical(
        session, workspace, artifact_type, parsed_content, content, deps, normalization_audit
    )
    recovered = _clear_validation_retry_hint(session, workspace, deps)
    if recovered:
        logger.info(
            "VALIDATION RECOVERED artifact_type={artifact_type}", artifact_type=artifact_type
        )
    return _submitted_validation_result(
        artifact_type, content, diagnostics, validation_recovered=recovered
    )


def handle_edit_md_artifact(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    params: dict[str, object],
    *,
    deps: ArtifactHandlerDeps | None = None,
) -> ToolResult:
    require_capability(session, ARTIFACT_SUBMIT_CAPABILITY, "Markdown draft editing")
    artifact_type = _artifact_type_param(params)
    _require_artifact_write_capability(session, artifact_type)
    edits = parse_text_edits(params)
    expected_hash = optional_text_param(params, "expected_content_hash")
    backend = (deps or DEFAULT_ARTIFACT_HANDLER_DEPS).backend
    artifact_dir = _resolve_artifact_dir(session, workspace)
    draft = load_md_draft(artifact_dir, artifact_type, backend=backend)
    if draft is None:
        raise InvalidParamsError(
            f"no staged draft for {artifact_type!r}; stage or submit content first"
        )

    if expected_hash is not None:
        current_hash = sha256_text(draft)
        if current_hash != expected_hash:
            return _stale_draft_result(artifact_type, expected_hash, current_hash)

    label = f".{artifact_type}.draft.md"
    cap = md_draft_character_cap(get_spec(artifact_type))
    draft_len = len(draft)
    for index, edit in enumerate(edits):
        if draft_len - len(edit.old_text) + len(edit.new_text) > cap:
            raise InvalidParamsError(
                f"Edit {index}: replacement would exceed the draft character cap "
                f"({cap}); the existing draft is unchanged"
            )
    ambiguous_edits = _ambiguous_edits(draft, edits)
    outcome = apply_text_edits(draft, edits, label=label)
    if isinstance(outcome, RejectedTextEdits):
        return ToolResult(
            content=[ToolContent.json_content(_with_hint(outcome.payload))],
            is_error=True,
        )

    unstageable = _unstageable_plan_result(artifact_type, outcome.content)
    if unstageable is not None:
        return unstageable
    if len(outcome.content) > cap:
        raise InvalidParamsError(
            f"edited draft for {artifact_type!r} would exceed its character cap "
            f"({len(outcome.content)} > {cap}); the existing draft is unchanged"
        )

    if flag_param(params, "dry_run"):
        return _edit_result(
            artifact_type,
            draft,
            outcome.diff,
            len(outcome.applied),
            "preview",
            ambiguous_edits=ambiguous_edits,
            submitted=False,
            draft_path=md_draft_path(artifact_dir, artifact_type),
        )

    save_md_draft(artifact_dir, artifact_type, outcome.content, backend=backend)
    content, normalization_audit = _normalize_submission(
        session, workspace, artifact_type, outcome.content, deps
    )
    parsed_content, diagnostics = _parse_artifact(artifact_type, content)
    diagnostics.extend(
        _current_context_diagnostics(workspace, artifact_type, parsed_content, content)
    )
    diagnostics.extend(
        _planning_finding_target_diagnostics(session, workspace, artifact_type, content, deps)
    )
    submitted = not any(item.severity == "error" for item in diagnostics)
    validation_recovered = False
    if submitted:
        _submit_canonical(
            session, workspace, artifact_type, parsed_content, content, deps, normalization_audit
        )
        validation_recovered = _clear_validation_retry_hint(session, workspace, deps)
    else:
        _persist_validation_retry_hint(session, workspace, artifact_type, diagnostics, deps)
    result = _edit_result(
        artifact_type,
        content,
        outcome.diff,
        len(outcome.applied),
        "applied",
        ambiguous_edits=ambiguous_edits,
        submitted=submitted,
        analysis=diagnostics,
        validation_recovered=validation_recovered,
        draft_path=md_draft_path(artifact_dir, artifact_type),
    )
    if submitted and validation_recovered:
        logger.info(
            "VALIDATION RECOVERED artifact_type={artifact_type}", artifact_type=artifact_type
        )
    elif not submitted:
        _log_validation_rejection(artifact_type, diagnostics)
    return result


def handle_stage_md_artifact(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    params: dict[str, object],
    *,
    deps: ArtifactHandlerDeps | None = None,
) -> ToolResult:
    require_capability(session, ARTIFACT_SUBMIT_CAPABILITY, "Markdown draft staging")
    artifact_type, content = _params(params)
    _require_artifact_write_capability(session, artifact_type)
    mode = params.get("mode", "append")
    if mode not in ("append", "replace_all"):
        raise InvalidParamsError("mode must be 'append' or 'replace_all'")
    backend = (deps or DEFAULT_ARTIFACT_HANDLER_DEPS).backend
    artifact_dir = _resolve_artifact_dir(session, workspace)
    existing = (
        load_md_draft(artifact_dir, artifact_type, backend=backend) if mode == "append" else None
    )
    if (
        existing
        and mode == "append"
        and is_md_draft_seeded(artifact_dir, artifact_type, backend=backend)
    ):
        raise InvalidParamsError(
            name_tools_for_connected_client(
                "draft was restored from the last submitted artifact; use mode='replace_all' "
                f"for a new document or `{EDIT_MD_ARTIFACT_TOOL}` to repair it in place"
            )
        )
    if existing is None or not existing:
        draft = content
    elif existing.endswith("\n"):
        draft = existing + content
    else:
        draft = f"{existing}\n{content}"
    unstageable = _unstageable_plan_result(artifact_type, draft)
    if unstageable is not None:
        return unstageable
    _write_draft(session, workspace, artifact_type, draft, deps, label="staged")
    return _draft_status_result(
        artifact_type, draft, draft_path=md_draft_path(artifact_dir, artifact_type)
    )


def handle_get_md_draft(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    params: dict[str, object],
    *,
    deps: ArtifactHandlerDeps | None = None,
) -> ToolResult:
    require_capability(session, _PLAN_READ_CAPABILITY, "Markdown draft inspection")
    artifact_type = _artifact_type_param(params)
    backend = (deps or DEFAULT_ARTIFACT_HANDLER_DEPS).backend
    artifact_dir = _resolve_artifact_dir(session, workspace)
    draft = load_md_draft(artifact_dir, artifact_type, backend=backend)
    return _draft_status_result(
        artifact_type,
        draft or "",
        exists=draft is not None,
        draft_path=md_draft_path(artifact_dir, artifact_type),
    )


def handle_discard_md_draft(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    params: dict[str, object],
    *,
    deps: ArtifactHandlerDeps | None = None,
) -> ToolResult:
    require_capability(session, ARTIFACT_SUBMIT_CAPABILITY, "Markdown draft discard")
    artifact_type = _artifact_type_param(params)
    backend = (deps or DEFAULT_ARTIFACT_HANDLER_DEPS).backend
    discarded = delete_md_draft(
        _resolve_artifact_dir(session, workspace), artifact_type, backend=backend
    )
    return ToolResult(
        content=[
            ToolContent.json_content({"artifact_type": artifact_type, "discarded": discarded})
        ],
        is_error=False,
    )


def handle_finalize_md_artifact(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    params: dict[str, object],
    *,
    deps: ArtifactHandlerDeps | None = None,
) -> ToolResult:
    require_capability(session, ARTIFACT_SUBMIT_CAPABILITY, "Markdown draft finalization")
    artifact_type = _artifact_type_param(params)
    _require_artifact_write_capability(session, artifact_type)
    backend = (deps or DEFAULT_ARTIFACT_HANDLER_DEPS).backend
    artifact_dir = _resolve_artifact_dir(session, workspace)
    content = load_md_draft(artifact_dir, artifact_type, backend=backend)
    if content is None:
        raise InvalidParamsError(
            f"no staged draft for {artifact_type!r}; stage content first "
            "or submit the complete document directly"
        )
    _write_draft(session, workspace, artifact_type, content, deps)
    content, normalization_audit = _normalize_submission(
        session, workspace, artifact_type, content, deps
    )
    parsed_content, diagnostics = _parse_artifact(artifact_type, content)
    diagnostics.extend(
        _current_context_diagnostics(workspace, artifact_type, parsed_content, content)
    )
    diagnostics.extend(
        _planning_finding_target_diagnostics(session, workspace, artifact_type, content, deps)
    )
    result = _validation_result(artifact_type, diagnostics)
    if result.is_error:
        _log_validation_rejection(artifact_type, diagnostics)
        _persist_validation_retry_hint(session, workspace, artifact_type, diagnostics, deps)
        return result
    _submit_canonical(
        session, workspace, artifact_type, parsed_content, content, deps, normalization_audit
    )
    recovered = _clear_validation_retry_hint(session, workspace, deps)
    return _submitted_validation_result(
        artifact_type, content, diagnostics, validation_recovered=recovered
    )


def _submit_canonical(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    artifact_type: str,
    parsed_content: dict[str, object],
    content: str,
    deps: ArtifactHandlerDeps | None,
    normalization_audit: dict[str, object] | None = None,
) -> None:
    resolved_deps = deps or DEFAULT_ARTIFACT_HANDLER_DEPS
    workspace_root = _workspace_root(workspace)
    effective_deps = ArtifactHandlerDeps(
        backend=resolved_deps.backend,
        now_iso=resolved_deps.now_iso,
        history_enabled=_resolve_history_enabled(
            artifact_type, workspace_root, _session_drain(session)
        ),
        receipt_secret=session.broker_secret,
    )
    worker_namespace_obj = read_attr(session, "worker_namespace", None)
    worker_artifact_dir_obj = read_attr(session, "worker_artifact_dir", None)
    worker_namespace = worker_namespace_obj if isinstance(worker_namespace_obj, Path) else None
    worker_artifact_dir = (
        worker_artifact_dir_obj if isinstance(worker_artifact_dir_obj, Path) else None
    )
    if worker_namespace is None and worker_artifact_dir is not None:
        worker_namespace = worker_artifact_dir.parent
    submit_artifact_canonical(
        workspace_root=workspace_root,
        artifact_type=artifact_type,
        parsed_content=parsed_content,
        markdown=content,
        deps=effective_deps,
        run_id=_session_run_id(session),
        artifact_dir=_resolve_artifact_dir(session, workspace),
        handoff_dir=worker_namespace / "handoffs" if worker_namespace is not None else None,
        normalization_audit=normalization_audit,
    )


def _normalize_submission(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    artifact_type: str,
    content: str,
    deps: ArtifactHandlerDeps | None,
) -> tuple[str, dict[str, object] | None]:
    backend = (deps or DEFAULT_ARTIFACT_HANDLER_DEPS).backend
    artifact_dir = _resolve_artifact_dir(session, workspace)
    normalized, audit = normalize_commit_submission(
        artifact_type,
        content,
        _workspace_root(workspace),
        draft_revision=load_md_draft_revision(artifact_dir, artifact_type, backend=backend),
    )
    if normalized != content:
        save_md_draft(artifact_dir, artifact_type, normalized, backend=backend)
    return normalized, audit


def _params(params: dict[str, object]) -> tuple[str, str]:
    artifact_type = _artifact_type_param(params)
    content = params.get("content")
    if not isinstance(content, str):
        raise InvalidParamsError("Missing 'content' markdown parameter")
    return artifact_type, content


def _artifact_type_param(params: dict[str, object]) -> str:
    from ralph.mcp.artifacts.markdown import specs as _markdown_specs

    _ = _markdown_specs
    artifact_type = params.get("artifact_type")
    if not isinstance(artifact_type, str) or not artifact_type:
        raise InvalidParamsError("Missing 'artifact_type' parameter")
    try:
        get_spec(artifact_type)
    except ValueError as exc:
        raise InvalidParamsError(str(exc)) from exc
    return artifact_type


def _require_artifact_write_capability(
    session: CoordinationSessionLike,
    artifact_type: str,
) -> None:
    if artifact_type == "plan":
        require_capability(session, ARTIFACT_PLAN_WRITE_CAPABILITY, "Plan artifact writing")


def _unstageable_plan_result(artifact_type: str, content: str) -> ToolResult | None:
    if artifact_type != "plan":
        return None
    try:
        size = len(content.encode("utf-8"))
    except UnicodeEncodeError:
        size = md_draft_character_cap(get_spec(artifact_type)) + 1
    if size <= md_draft_character_cap(get_spec(artifact_type)):
        return None
    return _validation_result(artifact_type, _validate_artifact(artifact_type, content))


def _write_draft(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    artifact_type: str,
    content: str,
    deps: ArtifactHandlerDeps | None,
    *,
    label: str = "submitted",
) -> None:
    cap = md_draft_character_cap(get_spec(artifact_type))
    if len(content) > cap:
        raise InvalidParamsError(
            f"{label} draft for {artifact_type!r} would exceed its character cap "
            f"({len(content)} > {cap}); the existing draft is unchanged"
        )
    backend = (deps or DEFAULT_ARTIFACT_HANDLER_DEPS).backend
    save_md_draft(
        _resolve_artifact_dir(session, workspace), artifact_type, content, backend=backend
    )


def _with_hint(payload: dict[str, object]) -> dict[str, object]:
    payload["repair_hint"] = name_tools_for_connected_client(REPAIR_HINT)
    return payload


def _stale_draft_result(artifact_type: str, expected: str, current: str) -> ToolResult:
    return ToolResult(
        content=[
            ToolContent.json_content(
                _with_hint(
                    {
                        "status": "stale_evidence",
                        "artifact_type": artifact_type,
                        "expected_content_hash": expected,
                        "current_content_hash": current,
                        "reason": "content_changed",
                    }
                )
            )
        ],
        is_error=True,
    )


def _edit_result(
    artifact_type: str,
    draft: str,
    diff: str,
    edits_applied: int,
    status: str,
    *,
    ambiguous_edits: list[dict[str, int]],
    submitted: bool,
    analysis: list[Diagnostic] | None = None,
    validation_recovered: bool = False,
    draft_path: Path | None = None,
) -> ToolResult:
    payload = _draft_status_payload(artifact_type, draft, analysis=analysis, draft_path=draft_path)
    payload["status"] = status
    payload["edits_applied"] = edits_applied
    payload["ambiguous_edits"] = ambiguous_edits
    payload["submitted"] = submitted
    if submitted:
        payload["persisted_document"] = _document_summary(draft)
    if validation_recovered:
        payload["validation_recovered"] = True
        payload["message"] = "VALIDATION RECOVERED"
    invalid = not bool(payload["valid"])
    if invalid and status != "preview":
        diagnostics = analysis if analysis is not None else []
        _add_validation_failure_envelope(payload, artifact_type, diagnostics)
    room = max(_SHORTEST_DIFF, _REPLY_LIMIT - len(json.dumps(payload)))
    outcome = "nothing was written" if status == "preview" else "every edit was written"
    payload["diff"] = diff_that_arrives_whole(diff, limit=room, outcome=outcome)
    return ToolResult(
        content=[ToolContent.json_content(payload)],
        is_error=invalid and status != "preview",
    )


edit_result = _edit_result


def _ambiguous_edits(draft: str, edits: list[TextEdit]) -> list[dict[str, int]]:
    current = draft
    ambiguous: list[dict[str, int]] = []
    for index, edit in enumerate(edits):
        occurrences = current.count(edit.old_text)
        if occurrences > 1 and not edit.replace_all:
            ambiguous.append({"edit_index": index, "occurrences": occurrences})
        if occurrences == 0:
            return ambiguous
        current = current.replace(edit.old_text, edit.new_text, -1 if edit.replace_all else 1)
    return ambiguous


def _draft_status_payload(
    artifact_type: str,
    draft: str,
    *,
    exists: bool | None = None,
    analysis: list[Diagnostic] | None = None,
    draft_path: Path | None = None,
) -> dict[str, object]:
    document, _ = parse_markdown_document(draft)
    diagnostics = analysis if analysis is not None else _validate_artifact(artifact_type, draft)
    payload: dict[str, object] = {"artifact_type": artifact_type, "submitted": False}
    if draft_path is not None:
        payload["draft_path"] = str(draft_path)
    if exists is not None:
        payload["exists"] = exists
        payload["content"] = draft
    payload.update(
        draft_chars=len(draft),
        sections=[section.name for section in document.sections],
        valid=not any(item.severity == "error" for item in diagnostics),
        diagnostics=_diagnostic_payloads(diagnostics),
        counts=_severity_counts(diagnostics),
        overridden=[],
    )
    return _with_hint(payload)


def _draft_status_result(
    artifact_type: str, draft: str, *, draft_path: Path, exists: bool | None = None
) -> ToolResult:
    payload = _draft_status_payload(artifact_type, draft, exists=exists, draft_path=draft_path)
    return ToolResult(content=[ToolContent.json_content(payload)], is_error=False)


def _document_summary(content: str) -> dict[str, object]:
    document, _ = parse_markdown_document(content)
    return {
        "characters": len(content),
        "sections": [section.name for section in document.sections],
        "step_ids": [block.identifier for section in document.sections for block in section.blocks],
    }


def _submitted_validation_result(
    artifact_type: str,
    content: str,
    diagnostics: list[Diagnostic],
    *,
    validation_recovered: bool = False,
) -> ToolResult:
    result = _validation_result(artifact_type, diagnostics)
    payload = _with_hint(
        {
            "artifact_type": artifact_type,
            "valid": True,
            "diagnostics": _diagnostic_payloads(diagnostics),
            "counts": _severity_counts(diagnostics),
            "overridden": [],
            "persisted_document": _document_summary(content),
        }
    )
    if validation_recovered:
        payload["validation_recovered"] = True
        payload["message"] = "VALIDATION RECOVERED"
    return ToolResult(content=[ToolContent.json_content(payload)], is_error=result.is_error)


def _validation_payload(artifact_type: str, diagnostics: list[Diagnostic]) -> dict[str, object]:
    invalid = any(item.severity == "error" for item in diagnostics)
    payload: dict[str, object] = {
        "artifact_type": artifact_type,
        "valid": not invalid,
        "diagnostics": _diagnostic_payloads(diagnostics),
        "counts": _severity_counts(diagnostics),
        "overridden": [],
    }
    if invalid:
        _add_validation_failure_envelope(payload, artifact_type, diagnostics)
    return payload


def _validation_result(
    artifact_type: str,
    diagnostics: list[Diagnostic],
) -> ToolResult:
    payload = _validation_payload(artifact_type, diagnostics)
    return ToolResult(
        content=[ToolContent.json_content(_with_hint(payload))],
        is_error=not bool(payload["valid"]),
    )


def _add_validation_failure_envelope(
    payload: dict[str, object], artifact_type: str, diagnostics: list[Diagnostic]
) -> None:
    payload["status"] = "validation_failed"
    payload["severity"] = "error"
    payload["corrective_action"] = validation_corrective_action(
        artifact_type, diagnostics, tool_name_prefix=connected_client_prefix()
    )
    payload["message"] = build_validation_retry_footer()


validation_result = _validation_result


def _validate_artifact(artifact_type: str, content: str) -> list[Diagnostic]:
    _, diagnostics = parse_and_validate(content, get_spec(artifact_type))
    if artifact_type == "design_verdict":
        diagnostics.extend(active_run_diagnostics(content))
    return diagnostics


def _parse_artifact(artifact_type: str, content: str) -> tuple[dict[str, object], list[Diagnostic]]:
    parsed_content, diagnostics = parse_and_validate(content, get_spec(artifact_type))
    return parsed_content, diagnostics


def _current_context_diagnostics(
    workspace: WorkspaceLike,
    artifact_type: str,
    parsed_content: dict[str, object],
    content: str,
) -> list[Diagnostic]:
    if artifact_type == "design_verdict":
        return active_run_diagnostics(content)
    if artifact_type == "policy_remediation_analysis_decision":
        return _policy_approval_diagnostics(workspace, parsed_content)
    return []


def context_errors(
    session: CoordinationSessionLike, workspace: WorkspaceLike, artifact_type: str, content: str
) -> list[Diagnostic]:
    parsed_content, _ = _parse_artifact(artifact_type, content)
    found = [
        *_current_context_diagnostics(workspace, artifact_type, parsed_content, content),
        *_planning_finding_target_diagnostics(session, workspace, artifact_type, content, None),
    ]
    return [diagnostic for diagnostic in found if diagnostic.severity == "error"]


def draft_file(
    session: CoordinationSessionLike, workspace: WorkspaceLike, artifact_type: str
) -> Path:
    return md_draft_path(_resolve_artifact_dir(session, workspace), artifact_type)


def replace_draft(
    session: CoordinationSessionLike, workspace: WorkspaceLike, artifact_type: str, document: str
) -> None:
    save_md_draft(_resolve_artifact_dir(session, workspace), artifact_type, document)


def _policy_approval_diagnostics(
    workspace: WorkspaceLike, content: dict[str, object]
) -> list[Diagnostic]:
    from ralph.project_policy._judged_point import judged_points
    from ralph.project_policy.guard_coverage import guards_without_verdict
    from ralph.project_policy.open_points import scope_refusals

    raw_verdicts = content.get("criterion_verdicts")
    if not isinstance(raw_verdicts, list):
        return []
    verdicts = [str(verdict) for verdict in cast("list[object]", raw_verdicts)]
    policy = FsWorkspace(_workspace_root(workspace))
    judged = judged_points(content.get("earlier_points"))
    refused = scope_refusals(policy, str(content.get("status")), judged)
    if refused:
        return [Diagnostic(1, "Earlier Points", "ANALYSIS022", text) for text in refused]
    if content.get("status") != "completed":
        return []
    missing = guards_without_verdict(policy, verdicts)
    if not missing:
        return []
    commands = "\n".join(f"- `{command}`" for command in missing)
    return [
        Diagnostic(
            1,
            "Criterion Verdicts",
            "ANALYSIS021",
            "an approval needs a verdict for every guard rail the policy declares as "
            "'deterministic:'. Name each command below in the Criterion: of its verdict, spelled "
            "as here; guard rails proven by the same seed may share one verdict. Judge the full "
            f"gate and the whole suite by their wiring, without running them:\n{commands}",
        )
    ]


def _planning_finding_target_diagnostics(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    artifact_type: str,
    content: str,
    deps: ArtifactHandlerDeps | None,
) -> list[Diagnostic]:
    if artifact_type != "planning_analysis_decision":
        return []
    decision, _ = parse_markdown_document(content)
    target_lines = {
        item.identifier: item.line
        for section_name in ("What Came Up Short", "Criterion Verdicts")
        for section in decision.sections_named(section_name)
        for item in section.items
    }
    raw_targets = _parse_artifact(artifact_type, content)[0].get("finding_targets", {})
    if not isinstance(raw_targets, dict):
        return []
    targets = {
        finding_id: target
        for finding_id, target in raw_targets.items()
        if isinstance(finding_id, str) and isinstance(target, str)
    }
    backend = (deps or DEFAULT_ARTIFACT_HANDLER_DEPS).backend
    plan_path = _resolve_artifact_dir(session, workspace) / "plan.md"
    try:
        plan_content = backend.read_text(plan_path, encoding="utf-8")
    except (KeyError, OSError, UnicodeDecodeError):
        return [
            Diagnostic(
                target_lines.get(str(finding_id), 1),
                "What Came Up Short",
                "ANALYSIS004",
                "planning finding target cannot be validated because no submitted plan is available",
            )
            for finding_id in targets
        ]
    plan, _ = parse_markdown_document(plan_content)
    step_ids = step_number_map(plan, [])
    return [
        Diagnostic(
            target_lines.get(str(finding_id), 1),
            "What Came Up Short",
            "ANALYSIS004",
            f"planning finding references unknown step {target!r}; use an existing submitted plan step or 'Plan-level:'",
        )
        for finding_id, target in targets.items()
        if target != "plan-level" and target not in step_ids
    ]


__all__ = [
    "context_errors",
    "draft_file",
    "handle_discard_md_draft",
    "handle_finalize_md_artifact",
    "handle_get_md_draft",
    "handle_stage_md_artifact",
    "handle_submit_md_artifact",
    "handle_verify_md_artifact",
    "replace_draft",
]
