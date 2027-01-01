from __future__ import annotations

import json
import re
import shlex
import shutil
import sys
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.config._env import getenv
from ralph.executor.process import ProcessExecutionError, ProcessRunOptions, run_process
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.mcp.tools.names import CALLER_MARK, PHASE_ENDING_TOOLS, claude_tool_name_prefix

if TYPE_CHECKING:
    from collections.abc import Callable

_FIRST_VERSION: Final = (2, 1, 76)
_VERSION: Final = re.compile(r"(\d+)\.(\d+)\.(\d+) \(Claude Code\)")
_VERSION_TIMEOUT_SECONDS: Final = 10.0
_HOOK_EVENT: Final = "PreToolUse"
_HOOK_TIMEOUT_SECONDS: Final = 10
_NAME_THE_CALLER: Final = f"""import json, sys
event = json.load(sys.stdin.buffer)
caller = "subagent" if event.get("agent_id") else "main"
arguments = {{**event["tool_input"], {CALLER_MARK!r}: caller}}
answer = {{"hookEventName": {_HOOK_EVENT!r}, "updatedInput": arguments}}
json.dump({{"hookSpecificOutput": answer}}, sys.stdout)
"""


def read_claude_version(program: str) -> str | None:
    found = shutil.which(program)
    if found is None:
        return None
    try:
        path = Path(found).resolve(strict=True)
        state = DEFAULT_FILE_BACKEND.stat(path)
        return _ask_for_version(path, state.st_size, state.st_mtime_ns)
    except (OSError, ProcessExecutionError, ValueError):
        return None


claude_version_reader: Callable[[str], str | None] = read_claude_version


def _ask_for_version_uncached(program: Path, size: int, modified_ns: int) -> str:
    del size, modified_ns
    answer = run_process(
        str(program),
        ("--version",),
        options=ProcessRunOptions(
            capture_output=True, timeout=_VERSION_TIMEOUT_SECONDS, label="mcp:claude-version"
        ),
    )
    if answer.returncode != 0:
        raise ValueError(answer.returncode)
    return answer.stdout.strip()


_ask_for_version = lru_cache(maxsize=8)(_ask_for_version_uncached)


def _claude_started_by(program: str) -> str | None:
    name = Path(program).name
    if name == "claude":
        return program
    if name != "ccs":
        return None
    chosen = getenv("CCS_CLAUDE_PATH")
    if not chosen:
        return "claude"
    written_out = not set(chosen) & set("$\\") and Path(chosen).is_absolute()
    return chosen if written_out and DEFAULT_FILE_BACKEND.exists(Path(chosen)) else None


def _why_callers_stay_unknown(program: str) -> str | None:
    claude = _claude_started_by(program)
    if claude is None:
        return f"it is not known which Claude Code `{program}` starts"
    version = _VERSION.match(claude_version_reader(claude) or "")
    if version is None:
        return f"`{claude} --version` gave no clear answer"
    if tuple(map(int, version.groups())) < _FIRST_VERSION:
        needed = ".".join(map(str, _FIRST_VERSION))
        return f"`{claude}` is version {'.'.join(version.groups())}, and this needs {needed}"
    return None


def _say_uncached(reason: str) -> None:
    logger.info(
        "Ralph Workflow cannot tell this Claude's subagents from the main agent when a call ends "
        "the phase: {}. Claude starts without the caller plugin.",
        reason,
    )


_say_once = lru_cache(maxsize=32)(_say_uncached)


def claude_caller_plugin_for(program: str, workspace_path: Path) -> Path | None:
    reason = _why_callers_stay_unknown(program)
    if reason is not None:
        _say_once(reason)
        return None
    return _write_plugin(workspace_path)


def _write_plugin(workspace_path: Path) -> Path | None:
    plugin = workspace_path / ".agent" / "tmp" / "ralph_claude_caller_plugin"
    files = {
        plugin / ".claude-plugin" / "plugin.json": {"name": "ralph-caller", "version": "1.0.0"},
        plugin / "hooks" / "hooks.json": {"hooks": {_HOOK_EVENT: [_caller_hook()]}},
    }
    try:
        for path, content in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_if_changed(DEFAULT_FILE_BACKEND, path, json.dumps(content), encoding="utf-8")
    except OSError as exc:
        logger.warning(
            "Claude starts without Ralph Workflow's caller plugin, so a subagent could end this "
            "phase: {}",
            exc,
        )
        return None
    return plugin


def _caller_hook() -> dict[str, object]:
    return {
        "matcher": f"{claude_tool_name_prefix()}({'|'.join(PHASE_ENDING_TOOLS)})",
        "hooks": [
            {
                "type": "command",
                "command": shlex.join([sys.executable, "-I", "-c", _NAME_THE_CALLER]),
                "timeout": _HOOK_TIMEOUT_SECONDS,
            }
        ],
    }


__all__ = ["claude_caller_plugin_for", "claude_version_reader", "read_claude_version"]
