from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterator

DEFAULT_MAX_PROBES_PER_RUN: Final[int] = 3


class ProbeAllowance:
    def __init__(self, max_probes: int = DEFAULT_MAX_PROBES_PER_RUN) -> None:
        self._left = max_probes

    @property
    def none_left(self) -> bool:
        return self._left <= 0

    def take_one(self) -> None:
        self._left -= 1


_ALLOWANCE_OF_THIS_RUN: ContextVar[ProbeAllowance | None] = ContextVar(
    "ralph_probe_allowance_of_this_run", default=None
)


@contextmanager
def one_probe_allowance_per_run() -> Iterator[None]:
    token = _ALLOWANCE_OF_THIS_RUN.set(ProbeAllowance())
    try:
        yield
    finally:
        _ALLOWANCE_OF_THIS_RUN.reset(token)


def probe_allowance_of_this_run() -> ProbeAllowance | None:
    return _ALLOWANCE_OF_THIS_RUN.get()


__all__ = [
    "DEFAULT_MAX_PROBES_PER_RUN",
    "ProbeAllowance",
    "one_probe_allowance_per_run",
    "probe_allowance_of_this_run",
]
