from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable

FIRST_FAKE_PID: Final = 5_000_000


def no_other_processes(wanted: int, id_of: Callable[[int], int]) -> list[int]:
    del wanted, id_of
    return []


__all__ = ["FIRST_FAKE_PID", "no_other_processes"]
