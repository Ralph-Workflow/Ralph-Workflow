from __future__ import annotations

import os
from typing import TYPE_CHECKING

from ralph.agents.invoke.agent_scratch import scratch_env
from ralph.agents.invoke.agent_search_env import apply_safe_search_env
from ralph.agents.invoke.agent_temp_dir import contained_run_env
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_ENV
from ralph.process._spawn_env import scrub_activity_relay_controls

if TYPE_CHECKING:
    from pathlib import Path


def exec_child_env(
    cwd: Path, tmpdir: Path | None = None, workspace_root: Path | None = None
) -> dict[str, str]:
    root = workspace_root or cwd
    env = scrub_activity_relay_controls(dict(os.environ))
    env.pop("RALPH_BROKER_SECRET", None)
    env.pop(TOOL_NAME_PREFIX_ENV, None)
    env["PWD"] = str(cwd)
    env.pop("OLDPWD", None)
    if tmpdir is not None:
        env.update(contained_run_env(tmpdir))
    if (root / ".agent").is_dir():
        env.update(scratch_env(root))
    apply_safe_search_env(env)
    scrub_activity_relay_controls(env)
    return env


__all__ = ["exec_child_env"]
