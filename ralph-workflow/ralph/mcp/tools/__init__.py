from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ralph.mcp.tools._exec_job_tools import handle_exec_wait
    from ralph.mcp.tools._exec_jobs import (
        ExecJobError,
        ExecJobRegistry,
        JobResult,
        JobSnapshot,
        ProgressSubscription,
    )

_EXEC_JOB_EXPORTS = frozenset(
    {
        "ExecJobError",
        "ExecJobRegistry",
        "JobResult",
        "JobSnapshot",
        "ProgressSubscription",
    }
)


_EXEC_JOB_TOOL_EXPORTS = frozenset({"handle_exec_wait"})


def __getattr__(name: str) -> object:
    if name in _EXEC_JOB_EXPORTS:
        module = importlib.import_module("ralph.mcp.tools._exec_jobs")
        exported: object = getattr(module, name)
        return exported
    if name in _EXEC_JOB_TOOL_EXPORTS:
        tools = importlib.import_module("ralph.mcp.tools._exec_job_tools")
        handler: object = getattr(tools, name)
        return handler
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(_EXEC_JOB_EXPORTS | _EXEC_JOB_TOOL_EXPORTS)


__all__ = [
    "ExecJobError",
    "ExecJobRegistry",
    "JobResult",
    "JobSnapshot",
    "ProgressSubscription",
    "handle_exec_wait",
]
