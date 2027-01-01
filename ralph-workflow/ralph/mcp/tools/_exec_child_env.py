from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final

from ralph.agents.invoke.agent_scratch import scratch_env
from ralph.agents.invoke.agent_search_env import apply_safe_search_env
from ralph.agents.invoke.agent_temp_dir import contained_run_env
from ralph.mcp.tools.answer_limit import ANSWER_LIMIT_ENV
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_ENV
from ralph.mcp.tools.reply_budget import REPLY_BUDGET_ENV
from ralph.process._spawn_env import child_env_for_spawn, scrub_activity_relay_controls

if TYPE_CHECKING:
    from pathlib import Path


_TMPDIR_OF_A_COMMAND: Final[str] = "[a private folder, new for each command]"


def exec_child_env(
    cwd: Path, tmpdir: Path | str | None = None, workspace_root: Path | None = None
) -> dict[str, str]:
    root = workspace_root or cwd
    env = scrub_activity_relay_controls(dict(os.environ))
    env.pop("RALPH_BROKER_SECRET", None)
    env.pop(TOOL_NAME_PREFIX_ENV, None)
    env.pop(REPLY_BUDGET_ENV, None)
    env.pop(ANSWER_LIMIT_ENV, None)
    env["PWD"] = str(cwd)
    env.pop("OLDPWD", None)
    if tmpdir is not None:
        env.update(contained_run_env(tmpdir))
    if (root / ".agent").is_dir():
        env.update(scratch_env(root))
    apply_safe_search_env(env)
    scrub_activity_relay_controls(env)
    return env


def env_seen_by_commands(root: Path) -> dict[str, str]:
    return child_env_for_spawn(exec_child_env(root, _TMPDIR_OF_A_COMMAND, root), cwd=str(root))


__all__ = ["env_seen_by_commands", "exec_child_env"]
