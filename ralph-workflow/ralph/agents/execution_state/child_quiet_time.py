from __future__ import annotations


class ChildQuietTime:
    __slots__ = ("_checked_at", "_mark", "active_at")

    def __init__(self) -> None:
        self._mark: tuple[float, ...] = ()
        self._checked_at: float | None = None
        self.active_at: float | None = None

    def check(self, mark: tuple[float, ...], *, wall_now: float, monotonic_now: float) -> None:
        new = set(mark) - set(self._mark)
        if new:
            age = max(0.0, wall_now - max(new))
            if self._checked_at is not None:
                age = min(age, monotonic_now - self._checked_at)
            self.active_at = monotonic_now - age
        self._mark = mark
        self._checked_at = monotonic_now


__all__ = ["ChildQuietTime"]
