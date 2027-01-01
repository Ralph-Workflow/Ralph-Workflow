from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from ralph.pipeline.publication_gate import PublicationGateResult

_RELEVANT_SHARE: Final[float] = 0.1
_RELEVANT_SECONDS: Final[float] = 30.0
_CLOCK_TOLERANCE_SECONDS: Final[float] = 1.0
_GIBIBYTE: Final[int] = 1024**3
_MEBIBYTE: Final[int] = 1024**2


def _shown_size(size: int) -> str:
    if size >= _GIBIBYTE:
        return f"{round(size / _GIBIBYTE, 1):g} GiB"
    return f"{size / _MEBIBYTE:.0f} MiB"


def memory_notice(result: PublicationGateResult) -> str:
    stall, elapsed = result.memory_stall, result.elapsed_seconds
    if stall is None or result.passed or stall.seconds > elapsed + _CLOCK_TOLERANCE_SECONDS:
        return ""
    if stall.seconds < min(_RELEVANT_SECONDS, _RELEVANT_SHARE * elapsed):
        return ""
    return (
        f"Short of memory: for {min(stall.seconds, elapsed):.0f} of {elapsed:.0f} s nothing in "
        "this run's process group could go on, because everything in it was waiting for memory. "
        f"A memory limit of {_shown_size(stall.limit_bytes)} was reached in that run "
        f"(`{stall.limit_file}`). Steps that ran into a time limit may have been cut off because "
        "of it. Repeating the whole command under the same conditions does not help. What can "
        "help: fewer heavy steps at once, or a higher limit, which only the person who set up "
        "this machine can change. A check that the output names as failed is still a real failure."
    )


__all__ = ["memory_notice"]
