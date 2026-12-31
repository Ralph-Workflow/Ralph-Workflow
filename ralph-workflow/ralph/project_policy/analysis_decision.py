from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from ralph.project_policy.pipeline_graph import DECISION_COMPLETED

if TYPE_CHECKING:
    from ralph.project_policy._judged_point import JudgedPoint

_FINDING: Final[re.Pattern[str]] = re.compile(
    r"Criterion:\s*(.*?)\.?\s*"
    r"Expected observation:\s*(.*?)\.?\s*"
    r"Verdict:\s*([^.]*?)\.?\s*"
    r"Evidence:\s*(.*?)\.?\s*"
    r"Location:\s*(.*?)\.?\s*$",
    re.DOTALL | re.IGNORECASE,
)


def _feedback(item: str) -> tuple[int, str]:
    match = _FINDING.search(item)
    if match is None:
        return 0, f"- {item}"
    fields: tuple[str | None, ...] = match.groups()
    criterion, expected, verdict, observed, location = (text or "" for text in fields)
    line = f"- {criterion}. Expected: {expected}. Evidence: {observed}. Location: {location}."
    if verdict.casefold() == "not evaluable":
        return 2, line
    return int("fact" in criterion.casefold().split()), line


@dataclass(frozen=True, slots=True)
class AnalysisDecision:
    status: str
    summary: str = ""
    what_came_up_short: list[str] = field(default_factory=list[str])
    how_to_fix: list[str] = field(default_factory=list[str])
    criterion_verdicts: list[str] = field(default_factory=list[str])
    open_points: list[str] = field(default_factory=list[str])
    earlier_points: tuple[JudgedPoint, ...] = ()
    artifact_missing: bool = False

    def is_completed(self) -> bool:
        return self.status == DECISION_COMPLETED

    def feedback_lines(self) -> list[str]:
        ranked = [_feedback(item) for item in self.what_came_up_short]
        return [line for wanted in range(3) for rank, line in ranked if rank == wanted]


__all__ = ["AnalysisDecision"]
