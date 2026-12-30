from __future__ import annotations

from enum import StrEnum


class PhaseExitWord(StrEnum):
    PRODUCED = "produced"
    COMPLETED = "completed"
    NO_ARTIFACT = "no artifact"
    TIME_LIMIT = "time limit reached, no result"
    FAILED = "failed"
    GATE_RED = "landed, publication gate red"
    SKIPPED = "skipped"
    RECOVERING = "recovering"


EXIT_GLYPHS: dict[str, str] = {
    PhaseExitWord.NO_ARTIFACT: "error",
    PhaseExitWord.TIME_LIMIT: "warning",
    PhaseExitWord.FAILED: "error",
    PhaseExitWord.GATE_RED: "warning",
    PhaseExitWord.SKIPPED: "arrow",
    PhaseExitWord.RECOVERING: "arrow",
}

__all__ = ["EXIT_GLYPHS", "PhaseExitWord"]
