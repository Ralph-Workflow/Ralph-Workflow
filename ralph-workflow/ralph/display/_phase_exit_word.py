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
    GATE_TIME_ONLY = "landed, publication gate failed on time only"
    GATE_INTERRUPTED = "landed, publication gate interrupted"
    GATE_UNPROVEN = "landed, publication gate failed, cause unproven"
    GATE_NOT_RUN = "landed, publication gate did not run"
    NOT_PUSHED = "landed locally, not pushed"
    NOT_PUSHED_GATE_RED = "landed locally, not pushed, publication gate red"
    NOT_PUSHED_GATE_TIMED_OUT = "landed locally, not pushed, publication gate timed out"
    NOT_PUSHED_GATE_NOT_STARTED = "landed locally, not pushed, publication gate could not start"
    NOT_PUSHED_GATE_TIME_ONLY = "landed locally, not pushed, publication gate failed on time only"
    NOT_PUSHED_GATE_INTERRUPTED = "landed locally, not pushed, publication gate interrupted"
    NOT_PUSHED_GATE_UNPROVEN = "landed locally, not pushed, publication gate failed, cause unproven"
    NOT_PUSHED_GATE_NOT_RUN = "landed locally, not pushed, publication gate did not run"
    SENT_BACK = "sent back"
    SKIPPED = "skipped"
    RECOVERING = "recovering"


EXIT_GLYPHS: dict[str, str] = {
    PhaseExitWord.NO_ARTIFACT: "error",
    PhaseExitWord.TIME_LIMIT: "warning",
    PhaseExitWord.FAILED: "error",
    PhaseExitWord.SENT_BACK: "sent_back",
    PhaseExitWord.SKIPPED: "arrow",
    PhaseExitWord.RECOVERING: "arrow",
    **{word: "warning" for word in PhaseExitWord if word.startswith("landed")},
}

__all__ = ["EXIT_GLYPHS", "PhaseExitWord"]
