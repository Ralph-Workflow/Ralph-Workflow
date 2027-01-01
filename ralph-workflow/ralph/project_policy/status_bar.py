from __future__ import annotations

import contextlib
import time
from typing import TYPE_CHECKING, cast

from loguru import logger

from ralph.display.parallel_display import phase_style_for_phase
from ralph.display.status_bar import StatusBarModel
from ralph.pipeline.status_bar_authority import (
    operation_status,
    show_operation_status,
    show_phase_status,
)
from ralph.project_policy.pipeline_graph import PHASE_ANALYSIS, PHASE_REMEDIATION

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from ralph.project_policy._readiness_assessment import ReadinessAssessment
    from ralph.workspace.scope import WorkspaceScope

NEUTRAL_PHASE_LABEL: str = "Running"


def readiness_footer_label(assessment: ReadinessAssessment) -> str | None:
    if not assessment.structure_complete:
        return "Policy files incomplete"
    if assessment.implementation_verified is None:
        return None
    if not assessment.implementation_verified:
        return "Policy ready, declared checks not confirmed"
    if not assessment.outcome_evidence_reviewed:
        return "Policy ready, declared checks partly confirmed"
    return "Policy ready, declared checks confirmed"


def push_readiness_assessment_status_bar(
    display: object,
    workspace_scope: WorkspaceScope,
    assessment: ReadinessAssessment,
    *,
    run_started_monotonic: float | None = None,
) -> None:
    label = readiness_footer_label(assessment)
    if label is None:
        return
    try:
        model = StatusBarModel(
            workspace_root=str(workspace_scope.root),
            phase_label=label,
            phase_style=phase_style_for_phase("policy_remediation"),
            run_started_monotonic=run_started_monotonic,
        )
        show_phase_status(display, model)
    except (OSError, RuntimeError, ValueError, AttributeError) as exc:
        logger.debug("readiness assessment status-bar push failed (non-fatal): {}", exc)


def push_remediation_status_bar(
    display: object,
    workspace_scope: WorkspaceScope,
    max_attempts: int,
    *,
    attempt: int = 1,
    run_started_monotonic: float | None = None,
) -> None:
    _push_round(
        display,
        StatusBarModel(
            workspace_root=str(workspace_scope.root),
            phase_label="Policy Remediation",
            phase_style=phase_style_for_phase(PHASE_REMEDIATION),
            outer_dev_iteration=attempt,
            outer_dev_cap=max_attempts,
            outer_label="Remediation",
            run_started_monotonic=run_started_monotonic,
        ),
    )


def push_review_status_bar(
    display: object,
    workspace_scope: WorkspaceScope,
    max_attempts: int,
    *,
    attempt: int = 1,
    run_started_monotonic: float | None = None,
) -> None:
    _push_round(
        display,
        StatusBarModel(
            workspace_root=str(workspace_scope.root),
            phase_label="Policy Review",
            phase_style=phase_style_for_phase(PHASE_ANALYSIS),
            outer_dev_iteration=attempt,
            outer_dev_cap=max_attempts,
            outer_label="Review",
            run_started_monotonic=run_started_monotonic,
        ),
    )


def _push_round(display: object, model: StatusBarModel) -> None:
    try:
        show_operation_status(display, model)
    except (OSError, RuntimeError, ValueError, AttributeError) as exc:
        logger.debug("policy round status-bar push failed (non-fatal): {}", exc)


def push_resumed_pipeline_status_bar(
    display: object,
    workspace_scope: WorkspaceScope,
    phase: str,
    *,
    run_started_monotonic: float | None = None,
) -> None:
    try:
        model = StatusBarModel(
            workspace_root=str(workspace_scope.root),
            phase_label=phase.replace("_", " ").title(),
            phase_style=phase_style_for_phase(phase),
            run_started_monotonic=run_started_monotonic,
        )
        show_phase_status(display, model)
    except (OSError, RuntimeError, ValueError, AttributeError) as exc:
        logger.debug("resumed pipeline status-bar push failed (non-fatal): {}", exc)


@contextlib.contextmanager
def remediation_status_bar_session(
    display: object,
    workspace_scope: WorkspaceScope,
    *,
    resumed_phase: str | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[float]:
    run_started: object | None = cast(
        "object | None", getattr(display, "run_started_monotonic", None)
    )
    idle = StatusBarModel(
        workspace_root=str(workspace_scope.root),
        phase_label=NEUTRAL_PHASE_LABEL,
        phase_style=phase_style_for_phase(""),
        run_started_monotonic=run_started if isinstance(run_started, float) else None,
    )
    try:
        with operation_status(display, idle=idle):
            yield run_started if isinstance(run_started, float) else clock()
    finally:
        if resumed_phase is not None:
            resumed_run_started = cast(
                "object | None", getattr(display, "run_started_monotonic", None)
            )
            push_resumed_pipeline_status_bar(
                display,
                workspace_scope,
                resumed_phase,
                run_started_monotonic=(
                    resumed_run_started if isinstance(resumed_run_started, float) else None
                ),
            )


__all__ = [
    "NEUTRAL_PHASE_LABEL",
    "push_readiness_assessment_status_bar",
    "push_remediation_status_bar",
    "push_resumed_pipeline_status_bar",
    "push_review_status_bar",
    "readiness_footer_label",
    "remediation_status_bar_session",
]
