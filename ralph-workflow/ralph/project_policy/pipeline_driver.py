from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Final

from ralph.phases.required_artifacts import clear_validation_retry_hint
from ralph.project_policy import (
    analysis,
    evidence,
    markers,
    open_points,
    remediation,
    validators,
)
from ralph.project_policy._point_kind import TrackedFile, no_file_is_tracked
from ralph.project_policy._readiness_assessment import ReadinessAssessment
from ralph.project_policy._review_scope import ReviewScope
from ralph.project_policy._wiring import wiring_problem, wiring_report
from ralph.project_policy.models import PolicyFinding, ReadinessResult, ReadinessStatus
from ralph.project_policy.pipeline_graph import (
    DECISION_COMPLETED,
    DECISION_OPEN_POINTS,
    DECISION_REQUEST_CHANGES,
    DEFAULT_ANALYSIS_CAP,
    PHASE_ANALYSIS,
    PHASE_REMEDIATION,
    TERMINAL_DONE,
    analysis_budget_spent,
    phase_definition,
    resolve_decision,
)
from ralph.project_policy.publication import refusal_report

if TYPE_CHECKING:
    from ralph.language_detector.models import ProjectStack
    from ralph.project_policy._command_outcome import CommandOutcome
    from ralph.project_policy.analysis import InvokePolicyAgent
    from ralph.project_policy.analysis_decision import AnalysisDecision
    from ralph.workspace.protocol import Workspace

EmitFn = Callable[[str], None]


MAX_MISSING_ANALYSIS_ARTIFACTS: Final[int] = 2
_COMPLETE_REVIEWS: Final = frozenset(
    {DECISION_COMPLETED, DECISION_OPEN_POINTS, DECISION_REQUEST_CHANGES}
)


def _noop_emit(message: str) -> None:
    pass


def _not_ready(
    findings: list[PolicyFinding],
    reason: str,
    command_outcomes: tuple[CommandOutcome, ...] = (),
    landing_refusals: Sequence[str] = (),
) -> ReadinessResult:
    return ReadinessResult(
        status=ReadinessStatus.BLOCKED,
        findings=findings,
        command_outcomes=command_outcomes,
        assessment=ReadinessAssessment(structure_complete=not any(f.blocking for f in findings)),
        report_lines=[
            reason,
            *([refusal_report(landing_refusals)] if landing_refusals else []),
            *remediation.render_blocked_report(findings),
        ],
    )


AttemptCallback = Callable[[int], None]
ReviewableTree = Callable[[], str]
RoundLandingCallback = Callable[[int], Sequence[str] | None]


def _noop_attempt_callback(attempt: int) -> None:
    pass


def _unknown_tree() -> str:
    return ""


def _review(
    workspace: Workspace,
    stack: ProjectStack,
    asked: open_points.OpenPoints,
    *,
    tree: str,
    invoke_agent: InvokePolicyAgent,
    emit: EmitFn,
    assessment: ReadinessAssessment,
    landing_refusals: Sequence[str],
    may_send_back: bool,
    is_tracked: TrackedFile,
) -> AnalysisDecision:
    decision = analysis.run_analysis_phase(
        workspace,
        stack,
        invoke_agent=invoke_agent,
        emit=emit,
        assessment=assessment,
        landing_refusals=landing_refusals,
        review=ReviewScope(asked, may_send_back=may_send_back),
    )
    if decision.artifact_missing:
        return decision
    submitted, decision = decision, open_points.within_scope(decision, asked, is_tracked)
    if submitted.is_completed() and not decision.is_completed():
        emit(
            "project-policy-readiness: 'completed' is no approval while an earlier point is "
            f"still open; treated as '{decision.status}'"
        )
    if submitted.status == DECISION_REQUEST_CHANGES and submitted != decision:
        emit(
            "project-policy-readiness: a false alarm whose input is no tracked file of the "
            f"project is planned and starts no round; the review counts as '{decision.status}'"
        )
    after = open_points.record_review(
        workspace,
        decision,
        tree=tree,
        decision_text=analysis.decision_text(workspace),
        begun=replace(
            asked, record_lost=asked.record_lost and decision.status not in _COMPLETE_REVIEWS
        ),
        is_tracked=is_tracked,
    )
    if after.points:
        emit(f"project-policy-readiness: the review leaves {after.summary}")
    return open_points.with_points_sent_back(decision, asked)


def _opening_phase(
    workspace: Workspace, entry_phase: str, tree: str, emit: EmitFn, *, only_points: bool
) -> str:
    if not only_points:
        open_points.begin_rounds(workspace)
        return entry_phase
    record = open_points.load(workspace)
    if not tree or record.record_lost or record.reviewed_tree != tree:
        return PHASE_ANALYSIS
    emit("project-policy-readiness: nothing changed since the last review of the open points")
    return TERMINAL_DONE


def run_policy_pipeline(
    workspace: Workspace,
    stack: ProjectStack,
    findings: list[PolicyFinding],
    *,
    invoke_agent: InvokePolicyAgent,
    entry_phase: str = PHASE_REMEDIATION,
    analysis_cap: int = DEFAULT_ANALYSIS_CAP,
    emit: EmitFn = _noop_emit,
    on_remediation_attempt: AttemptCallback = _noop_attempt_callback,
    on_review_attempt: AttemptCallback = _noop_attempt_callback,
    on_remediation_round_end: RoundLandingCallback = _noop_attempt_callback,
    landing_refusals: Sequence[str] = (),
    only_points: bool = False,
    reviewable_tree: ReviewableTree = _unknown_tree,
    probe_capture: remediation.CaptureProbe = remediation.no_capture_probe,
    is_tracked: TrackedFile = no_file_is_tracked,
) -> ReadinessResult:
    phase = _opening_phase(workspace, entry_phase, reviewable_tree(), emit, only_points=only_points)
    reviewed = only_points
    iteration = 0
    current = list(findings)
    feedback: AnalysisDecision | None = None
    blessed = False
    finished = only_points
    stalled_attempts = 0
    missing_artifacts = 0
    refusals = tuple(landing_refusals)

    try:
        while phase != TERMINAL_DONE:
            if phase == PHASE_REMEDIATION:
                on_remediation_attempt(iteration + 1)
                current_assessment = _assess(
                    workspace, stack, current, _collect_command_outcomes(workspace)
                )
                before = current
                current = remediation.run_remediation_phase(
                    workspace,
                    stack,
                    current,
                    invoke_agent=invoke_agent,
                    analysis_feedback=feedback,
                    emit=emit,
                    assessment=current_assessment,
                    landing_refusals=refusals,
                    probe_capture=probe_capture,
                )
                refusals = tuple(on_remediation_round_end(iteration + 1) or ())
                if refusals:
                    emit(refusal_report(refusals))
                progressed = remediation.made_progress(before, current)
                stalled_attempts = 0 if progressed else stalled_attempts + 1
                feedback = None
                phase = _route_after_remediation(current, iteration, analysis_cap, emit)
                if phase == PHASE_REMEDIATION:
                    iteration += 1
                continue

            if analysis_budget_spent(iteration, analysis_cap):
                phase = TERMINAL_DONE
                continue

            if any(f.blocking for f in current):
                iteration += 1
                phase = PHASE_REMEDIATION
                continue

            on_review_attempt(iteration + 1)
            asked = open_points.begin_review(
                workspace, follow_up=reviewed, may_send_back=not only_points
            )
            decision = _review(
                workspace,
                stack,
                asked,
                tree=reviewable_tree(),
                invoke_agent=invoke_agent,
                emit=emit,
                assessment=_assess(workspace, stack, current, _collect_command_outcomes(workspace)),
                landing_refusals=refusals,
                may_send_back=not only_points,
                is_tracked=is_tracked,
            )
            if decision.artifact_missing:
                missing_artifacts += 1
                emit(
                    "project-policy-readiness: the analysis agent submitted no usable decision "
                    f"({decision.summary}); "
                    + (
                        "retrying the review"
                        if missing_artifacts < MAX_MISSING_ANALYSIS_ARTIFACTS
                        else "ending readiness without a remediation round"
                    )
                )
                phase = (
                    PHASE_ANALYSIS
                    if missing_artifacts < MAX_MISSING_ANALYSIS_ARTIFACTS
                    else TERMINAL_DONE
                )
                continue
            reviewed = True
            if only_points:
                open_points.begin_rounds(workspace)
            route = resolve_decision(decision.status)
            if only_points or route.target == TERMINAL_DONE:
                if refusals:
                    iteration += 1
                    phase = PHASE_REMEDIATION
                    continue
                blessed = route.reset_loop
                finished = True
                phase = TERMINAL_DONE
                continue
            feedback = decision
            iteration += 1
            phase = route.target
    except remediation.RemediationInvocationError as exc:
        emit(
            f"project-policy-readiness: policy agent could not be launched "
            f"({exc}); continuing without a ready policy"
        )
        return _not_ready(
            current,
            f"project-policy-readiness: agent could not be launched ({exc})",
            landing_refusals=refusals,
        )

    return _finish(
        workspace,
        stack,
        current,
        blessed=blessed,
        finished=finished and not refusals,
        no_result=missing_artifacts >= MAX_MISSING_ANALYSIS_ARTIFACTS,
        emit=emit,
        stalled_attempts=stalled_attempts,
        landing_refusals=refusals,
    )


def _combined_policy_content_hash(
    workspace: Workspace,
    stack: ProjectStack,
) -> str:
    return evidence.evidence_signature(workspace, stack)


def _declared_gate_commands(workspace: Workspace) -> tuple[str, ...]:
    commands: list[str] = []
    for path in (f"{markers.CANONICAL_DIR}{name}" for name in markers.CORE_POLICY_FILES):
        if not workspace.exists(path):
            continue
        commands.extend(
            line[len(markers.COMMAND_MARKER) :].strip()
            for line in workspace.read(path).splitlines()
            if line.startswith(markers.COMMAND_MARKER)
        )
    return tuple(commands)


def _assess(
    workspace: Workspace,
    stack: ProjectStack,
    findings: list[PolicyFinding],
    outcomes: tuple[CommandOutcome, ...],
) -> ReadinessAssessment:
    structure_complete = not any(f.blocking for f in findings)
    implementation_verified = False
    if outcomes:
        expected_hash = _combined_policy_content_hash(workspace, stack)
        runnable = [outcome for outcome in outcomes if outcome.missing_dependency is None]
        implementation_verified = (
            bool(runnable)
            and all(
                outcome.verified and wiring_problem(workspace, outcome) is None
                for outcome in runnable
            )
            and all(outcome.policy_content_hash == expected_hash for outcome in outcomes)
        )
    outcome_evidence_reviewed = False
    if implementation_verified:
        recorded = {outcome.command for outcome in outcomes}
        outcome_evidence_reviewed = all(
            command in recorded for command in _declared_gate_commands(workspace)
        )
    return ReadinessAssessment(
        structure_complete=structure_complete,
        implementation_verified=implementation_verified,
        outcome_evidence_reviewed=outcome_evidence_reviewed,
    )


def _collect_command_outcomes(workspace: Workspace) -> tuple[CommandOutcome, ...]:
    raw_artifact = analysis.read_execution_outcomes(workspace)
    if raw_artifact:
        return raw_artifact
    return ()


def _route_after_remediation(
    current: list[PolicyFinding],
    iteration: int,
    analysis_cap: int,
    emit: EmitFn,
) -> str:
    if analysis_budget_spent(iteration, analysis_cap):
        emit(
            f"project-policy-readiness: analysis cap reached "
            f"({analysis_cap}), skipping further review"
        )
        return TERMINAL_DONE
    if any(f.blocking for f in current):
        return PHASE_REMEDIATION
    on_success = phase_definition(PHASE_REMEDIATION).on_success
    if on_success is None:
        return TERMINAL_DONE
    return on_success


def _not_ready_cause(current: list[PolicyFinding], stalled_attempts: int) -> str:
    if stalled_attempts == 0:
        return "project-policy-readiness: analysis budget exhausted"
    attempts = "attempt" if stalled_attempts == 1 else "attempts"
    return (
        f"project-policy-readiness: remediation made no progress in "
        f"{stalled_attempts} {attempts} ({len(current)} findings remain)"
    )


def _finish(
    workspace: Workspace,
    stack: ProjectStack,
    current: list[PolicyFinding],
    *,
    blessed: bool,
    finished: bool,
    no_result: bool,
    emit: EmitFn,
    stalled_attempts: int,
    landing_refusals: Sequence[str],
) -> ReadinessResult:
    command_outcomes = _collect_command_outcomes(workspace)
    residual = [text for outcome in command_outcomes if (text := outcome.residual_blocker)]
    if residual:
        emit(
            "project-policy-readiness: residual blockers for development:\n"
            + "\n".join(f"  - {text}" for text in residual)
        )
    unconfirmed = wiring_report(workspace, command_outcomes)
    if unconfirmed:
        emit(unconfirmed)
    record = open_points.load(workspace)
    outcome = "the review gave no result; still" if no_result else "finished with"
    if finished and not blessed:
        return ReadinessResult(
            status=ReadinessStatus.OPEN_POINTS,
            findings=current,
            command_outcomes=command_outcomes,
            assessment=ReadinessAssessment(structure_complete=not any(f.blocking for f in current)),
            review_due=record.needs_review,
            report_lines=[
                f"project-policy-readiness: {outcome} {record.summary}, not approved"
                + ("; planning is told about them" if record.points else "")
            ],
        )
    if not blessed:
        emit(
            "project-policy-readiness: could not reach a ready policy; "
            "continuing to the development run anyway"
            + (f"; planning gets {record.summary} from the review" if record.points else "")
        )
        return _not_ready(
            current,
            _not_ready_cause(current, stalled_attempts),
            command_outcomes=command_outcomes,
            landing_refusals=landing_refusals,
        )

    remaining = validators.validate_readiness(workspace, stack)
    blocking_remaining = [f for f in remaining if f.blocking]
    if blocking_remaining:
        return ReadinessResult(
            status=ReadinessStatus.BLOCKED,
            findings=remaining,
            command_outcomes=command_outcomes,
            assessment=_assess(workspace, stack, remaining, command_outcomes),
            report_lines=[
                "project-policy-readiness: analysis approved but the validator still reports findings",
                *remediation.render_blocked_report(remaining),
            ],
        )

    clear_validation_retry_hint(workspace, PHASE_REMEDIATION)
    clear_validation_retry_hint(workspace, PHASE_ANALYSIS)
    emit("project-policy-readiness: ready (validator clean, analysis approved)")
    return ReadinessResult(
        status=ReadinessStatus.READY,
        findings=remaining,
        command_outcomes=command_outcomes,
        assessment=_assess(workspace, stack, [], command_outcomes),
        report_lines=["project-policy-readiness: ready"],
    )


__all__ = ["run_policy_pipeline"]
