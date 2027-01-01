from __future__ import annotations

import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Final

from ralph.mcp.protocol.cycle_deadline_env import (
    development_warning_is_active,
    read_published_epoch,
)
from ralph.mcp.protocol.env import DEV_DEADLINE_EPOCH_ENV
from ralph.mcp.tools.client_tool_names import client_tool_name
from ralph.mcp.tools.names import DECLARE_COMPLETE_TOOL, EXEC_TOOL

if TYPE_CHECKING:
    from collections.abc import Iterator

_SHOWN_TITLES: Final = 5
_SHOWN_TITLE_LENGTH: Final = 80

_RUNNING: ContextVar[tuple[str, ...]] = ContextVar("ralph_running_subagents", default=())


@contextmanager
def running_subagents_scope(titles: tuple[str, ...]) -> Iterator[None]:
    token = _RUNNING.set(titles)
    try:
        yield
    finally:
        _RUNNING.reset(token)


def running_subagents_notice() -> str | None:
    titles = _RUNNING.get()
    now = time.time()
    if not titles or development_warning_is_active(now_epoch=now):
        return None
    count = len(titles)
    subject = "1 subagent is" if count == 1 else f"{count} subagents are"
    shown = [
        f"'{' '.join(title.split())[:_SHOWN_TITLE_LENGTH]}'" for title in titles[:_SHOWN_TITLES]
    ]
    more = f" and {count - _SHOWN_TITLES} more" if count > _SHOWN_TITLES else ""
    return (
        f"Not declared yet: {subject} still running: {', '.join(shown)}{more}. Ending your turn "
        "cancels them at once, even though OpenCode says you will be notified.\n"
        f"{_time_left(now)}To get their results, keep your turn going with other work, or wait "
        f"with `{client_tool_name(EXEC_TOOL)}` and the command `sleep 40`: results arrive "
        "between your tool calls.\n"
        f"To end anyway, call `{client_tool_name(DECLARE_COMPLETE_TOOL)}` again; a result you "
        "submitted stays valid."
    )


def _time_left(now: float) -> str:
    deadline = read_published_epoch(DEV_DEADLINE_EPOCH_ENV, os.environ.get)
    if deadline is None or deadline <= now:
        return ""
    return f"You have about {int((deadline - now) // 60)} minutes left. "


__all__ = ["running_subagents_notice", "running_subagents_scope"]
