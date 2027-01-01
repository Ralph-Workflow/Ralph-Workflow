from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from ralph.project_policy import markers, preflight, validators
from ralph.project_policy._findings import counted
from ralph.project_policy.check import READINESS_CHECK_COMMAND, write_check_launcher
from ralph.project_policy.pipeline_graph import PHASE_REMEDIATION
from ralph.prompts.payload_refs import sanitize_surrogates
from ralph.prompts.template_engine import render_template
from ralph.prompts.template_registry import (
    load_partial_templates,
    packaged_template_root,
)

PROMPT_TEMPLATE_NAME: str = "policy_remediation.jinja"


if TYPE_CHECKING:
    from ralph.language_detector.models import ProjectStack
    from ralph.project_policy._readiness_assessment import ReadinessAssessment
    from ralph.project_policy.analysis import InvokePolicyAgent
    from ralph.project_policy.analysis_decision import AnalysisDecision
    from ralph.project_policy.models import PolicyFinding
    from ralph.workspace.protocol import Workspace

EmitFn = Callable[[str], None]


CaptureProbe = Callable[["Workspace"], str]


def no_capture_probe(_workspace: Workspace) -> str:
    return ""


class RemediationInvocationError(RuntimeError):
    pass


def _noop_emit(message: str) -> None:
    pass


def _serialize_findings(findings: list[PolicyFinding]) -> str:
    items: list[str] = []
    for finding in findings:
        severity_label = "blocking" if finding.blocking else "warning"
        items.append(
            f"- requirement_id: {finding.requirement_id}\n"
            f"  path: {finding.path}\n"
            f"  severity: {severity_label}\n"
            f"  missing_evidence: {finding.missing_evidence}\n"
            f"  required_outcome: {finding.required_outcome}"
        )
    return "\n".join(items)


def _load_prompt_template() -> str:
    return (packaged_template_root() / PROMPT_TEMPLATE_NAME).read_text(encoding="utf-8")


def _render_prompt(
    findings: list[PolicyFinding],
    analysis_feedback: AnalysisDecision | None = None,
    *,
    workspace: Workspace | None = None,
    assessment: ReadinessAssessment | None = None,
    landing_refusals: Sequence[str] = (),
) -> str:
    feedback_lines = analysis_feedback.feedback_lines() if analysis_feedback is not None else []
    if analysis_feedback is not None and analysis_feedback.summary:
        feedback_lines.insert(0, f"- summary: {analysis_feedback.summary}")
    if assessment is not None:
        sc = "true" if assessment.structure_complete else "false"
        iv = "true" if assessment.implementation_verified else "false"
        oer = "true" if assessment.outcome_evidence_reviewed else "false"
    else:
        sc = iv = oer = "unknown"
    variables = {
        "readiness_structure_complete": sc,
        "readiness_implementation_verified": iv,
        "readiness_outcome_evidence_reviewed": oer,
        "findings_block": _serialize_findings(findings),
        "analysis_feedback_block": "\n".join(feedback_lines),
        "analysis_feedback_status": (
            analysis_feedback.status if analysis_feedback is not None else ""
        ),
        "analysis_feedback_summary": (
            analysis_feedback.summary if analysis_feedback is not None else ""
        ),
        "landing_refusals_block": "\n".join(f"- {reason}" for reason in landing_refusals),
        "canonical_dir": markers.CANONICAL_DIR,
        "gate_script_policy_path": f"{markers.CANONICAL_DIR}gate-script-policy.md",
        "approved_tools": ", ".join(sorted(markers.APPROVED_GATE_TOOLS)),
        "readiness_check_command": READINESS_CHECK_COMMAND,
        "applicability_overrides_path": markers.APPLICABILITY_OVERRIDES_PATH,
        "migrated_marker": markers.MIGRATED_MARKER_TEMPLATE.format(target="<canonical-filename>"),
        "agents_block_begin": markers.AGENTS_BLOCK_BEGIN,
        "agents_block_end": markers.AGENTS_BLOCK_END,
        "LAST_RETRY_ERROR": (
            _read_retry_hint(workspace, PHASE_REMEDIATION) if workspace is not None else ""
        ),
    }
    partials = load_partial_templates((packaged_template_root(),))
    return render_template(_load_prompt_template(), variables, partials)


def _read_retry_hint(workspace: Workspace, phase: str) -> str:
    from ralph.phases.required_artifacts import retry_hint_path

    path = retry_hint_path(phase)
    if not workspace.exists(path):
        return ""
    try:
        return workspace.read(path)
    except (OSError, RuntimeError, ValueError):
        return ""


def _write_prompt(workspace: Workspace, prompt_text: str) -> str:
    path = preflight.REMEDIATION_PROMPT_REL_PATH
    parent_dir = "/".join(path.split("/")[:-1])
    if parent_dir:
        workspace.mkdirs(parent_dir)
    workspace.write(path, sanitize_surrogates(prompt_text))
    return path


def _round_reason(
    findings: Sequence[PolicyFinding],
    analysis_feedback: AnalysisDecision | None,
    landing_refusals: Sequence[str],
) -> str:
    reasons: list[str] = []
    if analysis_feedback is not None:
        requested = len(analysis_feedback.what_came_up_short)
        reasons.append(
            f"{counted(requested, 'change')} requested by the analysis"
            if requested
            else f"the analysis ended as '{analysis_feedback.status}'"
        )
    if landing_refusals:
        reasons.append("the last policy commit was refused")
    if findings or not reasons:
        reasons.append(counted(len(findings), "open finding"))
    return ", ".join(reasons)


def run_remediation_phase(
    workspace: Workspace,
    stack: ProjectStack,
    findings: list[PolicyFinding],
    *,
    invoke_agent: InvokePolicyAgent,
    analysis_feedback: AnalysisDecision | None = None,
    emit: EmitFn = _noop_emit,
    assessment: ReadinessAssessment | None = None,
    landing_refusals: Sequence[str] = (),
    probe_capture: CaptureProbe = no_capture_probe,
) -> list[PolicyFinding]:
    prompt_text = _render_prompt(
        findings,
        analysis_feedback,
        workspace=workspace,
        assessment=assessment,
        landing_refusals=landing_refusals,
    )
    prompt_path = _write_prompt(workspace, prompt_text)
    write_check_launcher(workspace)
    schema_lines_before = _schema_lines(workspace)
    emit(
        "project-policy-readiness: invoking remediation agent "
        f"({_round_reason(findings, analysis_feedback, landing_refusals)})"
    )
    validated: list[list[PolicyFinding]] = []

    def findings_after_the_agent() -> list[PolicyFinding]:
        tried = probe_capture(workspace)
        if tried:
            emit(f"project-policy-readiness: {tried}")
        return validators.validate_readiness(workspace, stack)

    def resolved_a_finding() -> bool:
        validated.append(findings_after_the_agent())
        return made_progress(findings, validated[-1])

    success = bool(
        invoke_agent(
            phase=PHASE_REMEDIATION,
            prompt_path=prompt_path,
            progress_check=resolved_a_finding,
        )
    )
    if not validated:
        validated.append(findings_after_the_agent())
    undone = _undo_agent_freezes(workspace, schema_lines_before)
    if undone:
        validated.clear()
        emit(
            "project-policy-readiness: restored the schema marker of "
            f"{len(undone)} file(s) the remediation agent froze ({', '.join(undone)}); "
            "only the operator may freeze a policy file"
        )

    remaining = validated[-1] if validated else validators.validate_readiness(workspace, stack)
    if not made_progress(findings, remaining):
        emit(
            f"project-policy-readiness: remediation attempt made no progress "
            f"({len(remaining)} findings remain)"
        )
    elif remaining and not success:
        emit(
            f"project-policy-readiness: agent reported failure "
            f"({len(remaining)} findings remaining)"
        )
    return remaining


def _policy_paths(workspace: Workspace) -> list[str]:
    names = (*markers.CORE_POLICY_FILES, *markers.CONDITIONAL_POLICY_FILES.values())
    return [
        f"{markers.CANONICAL_DIR}{name}"
        for name in names
        if workspace.exists(f"{markers.CANONICAL_DIR}{name}")
    ]


def _first_line(content: str) -> str:
    return next((line for line in content.splitlines() if line.strip()), "")


def _schema_lines(workspace: Workspace) -> dict[str, str]:
    return {path: _first_line(workspace.read(path)) for path in _policy_paths(workspace)}


def _undo_agent_freezes(workspace: Workspace, before: dict[str, str]) -> list[str]:
    undone: list[str] = []
    for path, original in before.items():
        if markers.frozen_policy_version(original) is not None or not workspace.exists(path):
            continue
        content = workspace.read(path)
        current = _first_line(content)
        if markers.frozen_policy_version(current) is None:
            continue
        workspace.write(path, content.replace(current, original, 1))
        undone.append(path)
    return undone


def made_progress(before: list[PolicyFinding], after: list[PolicyFinding]) -> bool:
    if not after:
        return True
    return bool(Counter(map(_finding_key, before)) - Counter(map(_finding_key, after)))


def _finding_key(finding: PolicyFinding) -> tuple[str, str, str]:
    return (finding.requirement_id, finding.path, finding.missing_evidence)


def render_blocked_report(findings: list[PolicyFinding]) -> list[str]:
    return _render_blocked_report(findings)


def _render_blocked_report(findings: list[PolicyFinding]) -> list[str]:
    return [
        "project-policy-readiness: NOT READY (proceeding anyway)",
        *(
            (
                f"  - {finding.requirement_id}  path={finding.path}\n"
                f"      missing: {finding.missing_evidence}\n"
                f"      fix:     {finding.required_outcome}"
            )
            for finding in findings
        ),
    ]


render_remediation_prompt = _render_prompt

__all__ = [
    "PROMPT_TEMPLATE_NAME",
    "RemediationInvocationError",
    "made_progress",
    "render_blocked_report",
    "render_remediation_prompt",
    "run_remediation_phase",
]
