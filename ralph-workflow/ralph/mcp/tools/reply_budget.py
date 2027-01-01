from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.config._env import getenv
from ralph.timeout_defaults import EXEC_SOFT_REPLY_BUDGET_MS

if TYPE_CHECKING:
    from collections.abc import Mapping

REPLY_BUDGET_ENV: Final = "RALPH_MCP_REPLY_BUDGET_MS"


def reply_budget_seconds(env: Mapping[str, str] | None = None) -> float:
    stated = getenv(REPLY_BUDGET_ENV, env) or ""
    return (int(stated) if stated.isdecimal() else EXEC_SOFT_REPLY_BUDGET_MS) / 1000


__all__ = ["REPLY_BUDGET_ENV", "reply_budget_seconds"]
