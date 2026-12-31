from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final, cast

from ralph.display._tool_correlation import CALLED_TOOL_KEY
from ralph.mcp.tools.names import RalphToolName

if TYPE_CHECKING:
    from collections.abc import Iterator

_JOB_TOOLS: Final = (
    RalphToolName.EXEC,
    RalphToolName.UNSAFE_EXEC,
    RalphToolName.RAW_EXEC,
    RalphToolName.EXEC_WAIT,
    RalphToolName.EXEC_CANCEL,
)
_JOB_TOOL_NAMES: Final = frozenset(
    name
    for tool in _JOB_TOOLS
    for name in (tool.value, tool.with_prefix(tool_name_prefix="ralph_"), tool.as_claude_alias())
)


def still_running_job(metadata: dict[str, object], content: str) -> str | None:
    if _JOB_TOOL_NAMES.isdisjoint(_called_names(metadata)) or not content.startswith("{"):
        return None
    try:
        first_value: tuple[object, int] = json.JSONDecoder().raw_decode(content)
    except ValueError:
        return None
    if not isinstance(first_value[0], dict):
        return None
    reply = cast("dict[str, object]", first_value[0])
    job_id = reply.get("job_id")
    elapsed = reply.get("elapsed_s")
    if reply.get("running") is not True or not isinstance(job_id, str):
        return None
    after = f" after {elapsed:.0f} s" if isinstance(elapsed, int | float) else ""
    return f"still running{after} ({job_id})"


def _called_names(metadata: dict[str, object]) -> Iterator[str]:
    call_input = metadata.get("input")
    named = [metadata.get(key) for key in (CALLED_TOOL_KEY, "tool_name", "name", "tool")]
    if isinstance(call_input, dict):
        named.append(cast("dict[str, object]", call_input).get("ToolName"))
    return (name for name in named if isinstance(name, str))


__all__ = ["still_running_job"]
