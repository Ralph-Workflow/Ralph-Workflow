from __future__ import annotations

import math
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ralph.agents.timeout_clock import Clock


def cooldown_end_text(until_ms: int, clock: Clock) -> str:
    left_seconds = max(0, until_ms - int(clock.monotonic() * 1000)) / 1000
    ends_at = datetime.fromtimestamp(clock.epoch() + left_seconds).astimezone()
    return f"{ends_at:%H:%M}, {math.ceil(left_seconds / 60)} min left"


__all__ = ["cooldown_end_text"]
