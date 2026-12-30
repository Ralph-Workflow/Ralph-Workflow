from __future__ import annotations

import os as _os
import time as _time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from ralph.mcp.protocol.cycle_deadline_env import read_published_epoch
from ralph.mcp.protocol.env import DEV_DEADLINE_EPOCH_ENV
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = [
    "development_wrapup_notice",
    "session_before_warning",
    "session_warning_fired",
    "session_warning_scope",
]

_SESSION_BEFORE_WARNING: ContextVar[bool | None] = ContextVar(
    "ralph_session_before_warning", default=None
)


def session_before_warning() -> bool:
    return _SESSION_BEFORE_WARNING.get() is True


def session_warning_fired() -> bool:
    return _SESSION_BEFORE_WARNING.get() is False


@contextmanager
def session_warning_scope(before_warning: object) -> Iterator[None]:
    token = _SESSION_BEFORE_WARNING.set(bool(before_warning))
    try:
        yield
    finally:
        _SESSION_BEFORE_WARNING.reset(token)


def development_wrapup_notice() -> str:
    return name_tools_for_connected_client(_development_wrapup_text())


def _clock(epoch: float) -> str:
    return _time.strftime("%Y-%m-%d %H:%M", _time.localtime(epoch))


def _development_wrapup_text() -> str:
    deadline_epoch = read_published_epoch(DEV_DEADLINE_EPOCH_ENV, _os.environ.get)
    if deadline_epoch is None:
        return _STATIC_DEVELOPMENT_WRAPUP_NOTICE

    now = _time.time()
    remaining_minutes = max(0, int((deadline_epoch - now) // 60))
    action = (
        "dispatch another **independent ready group** (steps with no `Depends on:` path "
        "between any pair and pairwise disjoint `Files:` lists) only if it can finish and be "
        "integrated before the cut. Otherwise start nothing new: tell workers still running "
        "to stop and report what they have, integrate and verify it, then "
    )
    return (
        "⚠️ DEVELOPMENT-TIMEBOX WARNING — The uninterrupted development phase has passed "
        f"its configured warning point. Approximately **{remaining_minutes} minutes remaining** "
        f"before the session is force-cut. Sent at {_clock(now)}, cut at {_clock(deadline_epoch)} "
        "(local time). If the cut has passed, this is an old warning from a log: ignore it. "
        "Do everything reasonably possible to complete the "
        f"assigned task before submitting any artifact: {action}"
        "**submit the development result before the cut** rather than after it. Use partial only "
        "as an exceptional last resort, when the remaining work is literally impossible through "
        "any developer action available in this run and requires a physical-world, operator-only, "
        "or externally controlled action. Difficulty, elapsed time, and exhausted budget never "
        "qualify. Never submit completed unless every reported item and piece of evidence is "
        "truthful. When genuinely complete, use declare_complete."
    )


_STATIC_DEVELOPMENT_WRAPUP_NOTICE = (
    "⚠️ DEVELOPMENT-TIMEBOX WARNING — The uninterrupted development phase has passed "
    "its configured warning point. Do everything reasonably possible to complete the "
    "assigned task before submitting any artifact. If actionable work remains, return to "
    "it immediately. Use partial only as an exceptional last resort, when the remaining "
    "work is literally impossible through any developer action available in this run and "
    "requires a physical-world, operator-only, or externally controlled action. Difficulty, "
    "elapsed time, and exhausted budget never qualify. Never submit completed unless every "
    "reported item and piece of evidence is "
    "truthful. When genuinely complete, use declare_complete."
)
