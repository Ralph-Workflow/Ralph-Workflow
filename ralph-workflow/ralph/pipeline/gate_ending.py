from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ralph.pipeline.publication_gate import PublicationGateResult


class GateEnding(StrEnum):
    PASSED = "passed"
    RED = "red"
    TIMED_OUT = "timed out"
    NOT_STARTED = "could not start"
    TIME_ONLY = "failed on time only"
    INTERRUPTED = "interrupted"
    UNPROVEN = "failed, cause unproven"
    NOT_RUN = "did not run"


def ending_of(result: PublicationGateResult) -> GateEnding:
    no_failure_seen = result.only_time_failed or result.unproven
    endings = (
        (not result.has_run, GateEnding.NOT_RUN),
        (result.passed, GateEnding.PASSED),
        (result.invocation_error, GateEnding.NOT_STARTED),
        (result.timed_out and no_failure_seen, GateEnding.TIMED_OUT),
        (result.only_time_failed, GateEnding.TIME_ONLY),
        (result.inconclusive_runs > 0, GateEnding.INTERRUPTED),
        (result.unproven, GateEnding.UNPROVEN),
    )
    return next((ending for applies, ending in endings if applies), GateEnding.RED)


__all__ = ["GateEnding", "ending_of"]
