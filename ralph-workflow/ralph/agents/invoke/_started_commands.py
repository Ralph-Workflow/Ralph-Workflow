from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final, cast

from ralph.agents.idle_watchdog.command_tools import runs_a_command
from ralph.agents.idle_watchdog.open_command import program_name

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.agents.idle_watchdog import IdleWatchdog

_NATIVE_COMMAND_TOOLS: Final[frozenset[str]] = frozenset(
    {"bash", "exec_command", "execute_bash", "run_command", "shell"}
)
_FINISHED_STATES: Final[frozenset[object]] = frozenset({"completed", "error"})


def _is_still_running(raw: str) -> bool:
    try:
        event = cast("object", json.loads(raw, strict=False))
    except json.JSONDecodeError:
        return False
    if not isinstance(event, dict):
        return False
    part = cast("dict[str, object]", event).get("part")
    state = cast("dict[str, object]", part).get("state") if isinstance(part, dict) else None
    if not isinstance(state, dict):
        return True
    return cast("dict[str, object]", state).get("status") not in _FINISHED_STATES


def note_started_command(
    watchdog: IdleWatchdog,
    raw: str,
    tool_call: tuple[str, dict[str, object] | None],
    *,
    agent_has_no_child: Callable[[], bool],
) -> None:
    tool_name, arguments = tool_call
    native = tool_name.lower() in _NATIVE_COMMAND_TOOLS
    if not (native or runs_a_command(tool_name)) or not _is_still_running(raw):
        return
    given = arguments or {}
    watchdog.record_command_start(
        program_name(given.get("command") or given.get("CommandLine")) or tool_name,
        process_is_gone=agent_has_no_child if native else None,
    )


__all__ = ["note_started_command"]
