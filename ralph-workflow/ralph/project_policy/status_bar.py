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

    from ralph.workspace.scope import WorkspaceScope

NEUTRAL_PHASE_LABEL: str = "Running"


def _attr_or(obj: object, name: str, default: object) -> object:
    try:
        value: object = object.__getattribute__(obj, name)
    except AttributeError:
        return default
    return value


def format_readiness_footer_label(assessment: object | None) -> str:
    if assessment is None:
        return "Policy: -- -"
    s_attr = _attr_or(assessment, "structure_complete", default=False)
    i_attr = _attr_or(assessment, "implementation_verified", default=False)
    o_attr = _attr_or(assessment, "outcome_evidence_reviewed", default=False)
    s = "S*" if bool(s_attr) else "S-"
    i = "I*" if bool(i_attr) else "I-"
    o = "O*" if bool(o_attr) else "O-"
    return f"Policy: {s}/{i}/{o}"


_format_readiness_footer_label = format_readiness_footer_label


def push_readiness_assessment_status_bar(
    display: object,
    workspace_scope: WorkspaceScope,
    assessment: object | None,
    *,
    run_started_monotonic: float | None = None,
) -> None:
    label = _format_readiness_footer_label(assessment)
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
    "push_remediation_status_bar",
    "push_resumed_pipeline_status_bar",
    "push_review_status_bar",
    "remediation_status_bar_session",
]
