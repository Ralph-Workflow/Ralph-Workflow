from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

LockVerdict = Literal["live", "dead", "unknown"]


@dataclass(frozen=True, slots=True)
class LockHolderCheck:
    verdict: LockVerdict
    timed_out_after_s: float | None = None

    def describe(self) -> str:
        if self.verdict == "live":
            return "a live process holds it"
        if self.verdict == "dead":
            return "no process holds it"
        if self.timed_out_after_s is not None:
            return f"the check for its owner ran out of time after {self.timed_out_after_s:.1f}s"
        return "owner unknown, the check could not rule out that a process holds it"


__all__ = ["LockHolderCheck", "LockVerdict"]
