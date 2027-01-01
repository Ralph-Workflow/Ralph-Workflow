from __future__ import annotations

from dataclasses import dataclass

NOT_ASSESSED = "not assessed"


def _answer(value: bool | None) -> str:
    if value is None:
        return NOT_ASSESSED
    return "yes" if value else "no"


@dataclass(frozen=True)
class ReadinessAssessment:
    structure_complete: bool = False
    implementation_verified: bool | None = None
    outcome_evidence_reviewed: bool | None = None

    def as_dict(self) -> dict[str, bool | None]:
        return {
            "structure_complete": self.structure_complete,
            "implementation_verified": self.implementation_verified,
            "outcome_evidence_reviewed": self.outcome_evidence_reviewed,
        }

    def describe(self) -> str:
        files = "complete" if self.structure_complete else "incomplete"
        return f"Policy files: {files}. {self._declared_checks()}"

    def _declared_checks(self) -> str:
        if self.implementation_verified is None:
            return (
                "Whether the declared checks work has not been assessed yet; "
                "the next policy review does that."
            )
        if not self.implementation_verified:
            return "Declared checks: not confirmed in the last policy review."
        if not self.outcome_evidence_reviewed:
            return "Declared checks: the last policy review confirmed some, but did not try all."
        return "Declared checks: confirmed in the last policy review."


def prompt_answers(assessment: ReadinessAssessment | None) -> dict[str, str]:
    if assessment is None:
        return {f"readiness_{name}": NOT_ASSESSED for name in ReadinessAssessment().as_dict()}
    return {f"readiness_{name}": _answer(value) for name, value in assessment.as_dict().items()}


__all__ = ["NOT_ASSESSED", "ReadinessAssessment", "prompt_answers"]
