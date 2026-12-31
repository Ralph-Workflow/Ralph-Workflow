from __future__ import annotations

from enum import StrEnum


class PhaseExitWord(StrEnum):
    PRODUCED = "produced"
    COMPLETED = "completed"
    NO_ARTIFACT = "no artifact"
    TIME_LIMIT = "time limit reached, no result"
    FAILED = "failed"
    GATE_RED = "landed, publication gate red"
    GATE_TIMED_OUT = "landed, publication gate timed out"
    GATE_NOT_STARTED = "landed, publication gate could not start"
    NOT_PUSHED = "landed locally, not pushed"
    NOT_PUSHED_GATE_RED = "landed locally, not pushed, publication gate red"
    NOT_PUSHED_GATE_TIMED_OUT = "landed locally, not pushed, publication gate timed out"
    NOT_PUSHED_GATE_NOT_STARTED = "landed locally, not pushed, publication gate could not start"
    SENT_BACK = "sent back"
    SKIPPED = "skipped"
    RECOVERING = "recovering"


EXIT_GLYPHS: dict[str, str] = {
    PhaseExitWord.NO_ARTIFACT: "error",
    PhaseExitWord.TIME_LIMIT: "warning",
    PhaseExitWord.FAILED: "error",
    PhaseExitWord.GATE_RED: "warning",
    PhaseExitWord.GATE_TIMED_OUT: "warning",
    PhaseExitWord.GATE_NOT_STARTED: "warning",
    PhaseExitWord.NOT_PUSHED: "warning",
    PhaseExitWord.NOT_PUSHED_GATE_RED: "warning",
    PhaseExitWord.NOT_PUSHED_GATE_TIMED_OUT: "warning",
    PhaseExitWord.NOT_PUSHED_GATE_NOT_STARTED: "warning",
    PhaseExitWord.SENT_BACK: "sent_back",
    PhaseExitWord.SKIPPED: "arrow",
    PhaseExitWord.RECOVERING: "arrow",
}

__all__ = ["EXIT_GLYPHS", "PhaseExitWord"]
