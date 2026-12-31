from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ShownWait:
    since: float
    children_work: bool
    paused_at: float | None = None

    def seconds(self, now: float) -> float:
        return max(0.0, (now if self.paused_at is None else self.paused_at) - self.since)

    def may_go_on(self, now: float, *, within_seconds: float) -> bool:
        return self.paused_at is not None and now - self.paused_at < within_seconds


__all__ = ["ShownWait"]
