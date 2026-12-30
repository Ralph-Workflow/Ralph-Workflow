from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterator

LockIdentity = tuple[int, int, int, bytes]
LockScope = tuple[Path, str, str, Path]


@dataclass(frozen=True, slots=True)
class HeldLock:
    identity: LockIdentity
    verdict: Literal["live", "unknown"]
    pids: tuple[int, ...]


_HELD_LOCKS_OF_THIS_TICK: ContextVar[dict[LockScope, HeldLock] | None] = ContextVar(
    "ralph_git_held_locks_of_this_tick", default=None
)


@contextmanager
def lock_verdicts_of_one_tick() -> Iterator[None]:
    if _HELD_LOCKS_OF_THIS_TICK.get() is not None:
        yield
        return
    token = _HELD_LOCKS_OF_THIS_TICK.set({})
    try:
        yield
    finally:
        _HELD_LOCKS_OF_THIS_TICK.reset(token)


def held_locks_of_this_tick() -> dict[LockScope, HeldLock] | None:
    return _HELD_LOCKS_OF_THIS_TICK.get()


__all__ = [
    "HeldLock",
    "LockIdentity",
    "LockScope",
    "held_locks_of_this_tick",
    "lock_verdicts_of_one_tick",
]
