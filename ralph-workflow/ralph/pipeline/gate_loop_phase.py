from __future__ import annotations

from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed
from ralph.prompts.payload_refs import sanitize_surrogates

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.policy.models import PipelinePolicy

__all__ = [
    "GATE_FEEDBACK_START",
    "gate_feedback_waits_for",
    "publication_gate_loop_phase",
    "replace_gate_feedback",
    "take_back_gate_feedback",
    "write_loop_feedback",
]

GATE_FEEDBACK_START: Final[str] = "Publication gate `"


def _upstream_phases(policy: PipelinePolicy, phase: str) -> list[str]:
    return [
        name
        for name, definition in policy.phases.items()
        if definition.transitions.on_success == phase
    ]


def _is_loop_analysis(policy: PipelinePolicy, phase: str) -> bool:
    definition = policy.phases.get(phase)
    return (
        definition is not None
        and definition.role == "analysis"
        and definition.loop_policy is not None
        and bool(definition.transitions.on_loopback)
    )


def publication_gate_loop_phase(policy: PipelinePolicy, commit_phase: str) -> str | None:
    definition = policy.phases.get(commit_phase)
    if definition is None or definition.role != "commit":
        return None
    downstream = definition.transitions.on_success
    if downstream is not None and _is_loop_analysis(policy, downstream):
        return downstream
    frontier = [commit_phase]
    visited = {commit_phase}
    while frontier:
        upstream = [
            name
            for phase in frontier
            for name in _upstream_phases(policy, phase)
            if name not in visited
        ]
        for name in upstream:
            if _is_loop_analysis(policy, name):
                return name
        visited.update(upstream)
        frontier = upstream
    return None


def write_loop_feedback(root: Path, policy: PipelinePolicy, loop_phase: str, feedback: str) -> bool:
    loop_target = policy.phases[loop_phase].transitions.on_loopback
    if not loop_target:
        return False
    from ralph.phases.required_artifacts import retry_hint_path

    hint = root / retry_hint_path(loop_target, pipeline_policy=policy)
    hint.parent.mkdir(parents=True, exist_ok=True)
    return atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND, hint, sanitize_surrogates(feedback), tmp_path=hint.with_suffix(".tmp")
    )


def _feedback_left_by_the_gate(root: Path) -> list[Path]:
    from ralph.phases.required_artifacts import retry_hint_path

    pattern = root / retry_hint_path("*")
    return [hint for hint in sorted(pattern.parent.glob(pattern.name)) if _is_from_the_gate(hint)]


def _is_from_the_gate(hint: Path) -> bool:
    return hint.is_file() and hint.read_text(encoding="utf-8", errors="replace").startswith(
        GATE_FEEDBACK_START
    )


def gate_feedback_waits_for(root: Path, policy: PipelinePolicy, phase: str) -> bool:
    from ralph.phases.required_artifacts import retry_hint_path

    return _is_from_the_gate(root / retry_hint_path(phase, pipeline_policy=policy))


def take_back_gate_feedback(root: Path) -> None:
    try:
        for hint in _feedback_left_by_the_gate(root):
            hint.unlink(missing_ok=True)
            logger.info("The publication gate passes, so its old failure in {} is removed", hint)
    except OSError as exc:
        logger.warning("The old failure of the publication gate could not be removed: {}", exc)


def replace_gate_feedback(root: Path, feedback: str) -> bool:
    left = _feedback_left_by_the_gate(root)
    for hint in left:
        atomic_write_text_if_changed(
            DEFAULT_FILE_BACKEND,
            hint,
            sanitize_surrogates(feedback),
            tmp_path=hint.with_suffix(".tmp"),
        )
    return bool(left)
