from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ralph.project_policy.open_points import OpenPoints


@dataclass(frozen=True)
class ReviewScope:
    asked: OpenPoints
    may_send_back: bool = True
