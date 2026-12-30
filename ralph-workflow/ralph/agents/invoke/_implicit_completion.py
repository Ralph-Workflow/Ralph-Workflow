from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ralph.phases.required_artifacts import RequiredArtifact


def is_implicit_development_exit(required_artifact: RequiredArtifact | None) -> bool:
    return (
        required_artifact is not None
        and required_artifact.phase == "development"
        and required_artifact.artifact_type == "development_result"
    )


def exit_zero_needs_no_evidence(
    *, requires_completion_evidence: bool, required_artifact: RequiredArtifact | None
) -> bool:
    return not requires_completion_evidence or is_implicit_development_exit(required_artifact)


__all__ = ["exit_zero_needs_no_evidence", "is_implicit_development_exit"]
