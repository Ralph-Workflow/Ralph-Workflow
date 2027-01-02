from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.git_call_policy import GIT_FAILURES
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed
from ralph.pipeline.gate_loop_phase import gate_feedback_waits_for, take_back_gate_feedback
from ralph.pipeline.publication_gate import (
    commit_tree,
    declared_publication_gate,
    last_publication_gate_result,
    renew_publication_gate_feedback,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from ralph.policy.models import PipelinePolicy

_MARKER: Final[str] = ".agent/tmp/gate_passed_since.txt"


def _marked_phase(root: Path) -> str:
    try:
        return (root / _MARKER).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _mark(root: Path, phase: str) -> None:
    marker = root / _MARKER
    atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND, marker, phase, tmp_path=marker.with_suffix(".tmp")
    )


def forget_the_pass_outside_its_phase(root: Path, phase: str) -> None:
    if _marked_phase(root) in ("", phase):
        return
    try:
        (root / _MARKER).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("The note about a passed publication gate stays: {}", exc)


def _remove_a_failure_older_than_the_pass(root: Path) -> None:
    result = last_publication_gate_result(root)
    if result is None or not result.passed or not result.tree_sha:
        return
    if declared_publication_gate(root) != result.command:
        return
    if commit_tree(root, "HEAD") == result.tree_sha:
        take_back_gate_feedback(root)


@contextmanager
def gate_feedback_follows_the_start(
    root: Path, policy: PipelinePolicy, phase: str
) -> Generator[None]:
    forget_the_pass_outside_its_phase(root, phase)
    try:
        waited = gate_feedback_waits_for(root, policy, phase)
    except OSError as exc:
        logger.warning("The publication gate feedback could not be read: {}", exc)
        waited = False
    yield
    try:
        renew_publication_gate_feedback(root)
        _remove_a_failure_older_than_the_pass(root)
        if waited and not gate_feedback_waits_for(root, policy, phase):
            _mark(root, phase)
    except GIT_FAILURES as exc:
        logger.warning("The publication gate feedback could not be renewed: {}", exc)


def gate_passed_since_notice(root: Path, phase: str) -> str:
    if _marked_phase(root) != phase:
        return ""
    result = last_publication_gate_result(root)
    if result is None or not result.passed:
        return ""
    at_commit = f", at commit {result.checked_commit}" if result.checked_commit else ""
    return (
        f"The project check `{result.command}` that sent this phase back has passed since, on "
        f"tree {result.tree_sha[:12]} in {result.elapsed_seconds:.0f} s{at_commit}. "
        "Finish what is still open in the plan or was left half done. "
        "If nothing is open, say so and submit the result."
    )


__all__ = [
    "forget_the_pass_outside_its_phase",
    "gate_feedback_follows_the_start",
    "gate_passed_since_notice",
]
