from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


@dataclass(frozen=True, slots=True)
class AbsoluteResetTimestamp:
    reset_at_utc: datetime


__all__ = ["AbsoluteResetTimestamp"]
