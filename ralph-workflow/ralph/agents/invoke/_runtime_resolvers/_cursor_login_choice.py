from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ralph.agents.invoke._runtime_resolvers._cursor_login import CursorLogin


@dataclass(frozen=True)
class CursorLoginChoice:
    chosen: CursorLogin | None
    expired: tuple[CursorLogin, ...]

    def refusal_detail(self) -> str:
        if not self.expired:
            return "no Cursor login was found"
        return "; ".join(
            f"{login.source} login expired {_local_time(login.expires_at)}"
            for login in self.expired
        )


def _local_time(epoch_seconds: float | None) -> str:
    if epoch_seconds is None:
        return "at an unknown time"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch_seconds))


__all__ = ["CursorLoginChoice"]
