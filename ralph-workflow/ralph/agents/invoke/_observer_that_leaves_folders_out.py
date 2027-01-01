from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Callable


@runtime_checkable
class ObserverThatLeavesFoldersOut(Protocol):
    def leave_out(self, leaves_out: Callable[[str], bool]) -> None: ...
