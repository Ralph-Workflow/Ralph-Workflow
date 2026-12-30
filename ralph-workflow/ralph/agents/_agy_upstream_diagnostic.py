from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ralph.recovery.failure_classifier import _is_subscription_limit_message

if TYPE_CHECKING:
    from collections.abc import Mapping

_CLI_LOG_IN_HOME = Path(".gemini", "antigravity-cli", "cli.log")


def private_agy_cli_log_path(agent_env: Mapping[str, str], mcp_endpoint: str | None) -> Path | None:
    home = agent_env.get("HOME") if mcp_endpoint else None
    return Path(home) / _CLI_LOG_IN_HOME if home else None


_AGY_CLI_LOG_TAIL_BYTES = 4096
_AUTH_PATTERN = re.compile(
    r"(?:not logged in|authentication failed|failed to get OAuth token|OAuth failure|auth timed out)",
    re.IGNORECASE,
)
_CHAINED_AUTH_SUCCEEDED_PATTERN = re.compile(r"ChainedAuth succeeded", re.IGNORECASE)
_MODEL_PATTERN = re.compile(
    r"(?:model .*?(?:not recognized|not in local config)|failed to resolve model)", re.IGNORECASE
)
_QUOTA_RESET_PATTERN = re.compile(r"Resets in\s+((?:\d+[dhms])+)\b", re.IGNORECASE)
_PERMISSION_AUTO_DENY_PATTERN = re.compile(
    r"no output produced.*?permission.*?auto-denied", re.IGNORECASE | re.DOTALL
)
_PRINT_MODE_TIMEOUT_PATTERN = re.compile(
    r"Print mode: timed out after \d+ polls(?:\s*\(printed=\d+\))?", re.IGNORECASE
)


def agy_cli_log_start_offset(cli_log_path: Path | None) -> tuple[Path, int] | None:
    if cli_log_path is None:
        return None
    try:
        return cli_log_path, cli_log_path.stat().st_size
    except OSError:
        return cli_log_path, 0


def agy_fresh_cli_log_tail(cli_log_path: Path, start_offset: int) -> str:
    try:
        end_offset = cli_log_path.stat().st_size
        if end_offset <= start_offset:
            return ""
        read_offset = max(start_offset, end_offset - _AGY_CLI_LOG_TAIL_BYTES)
        with cli_log_path.open("rb") as log_file:
            log_file.seek(read_offset, os.SEEK_SET)
            return log_file.read(_AGY_CLI_LOG_TAIL_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _quota_reset_hint(evidence: str) -> str:
    reset = _QUOTA_RESET_PATTERN.search(evidence)
    return f" (resets in {reset.group(1)})" if reset else ""


def agy_quota_refusal_message(log_text: str) -> str:
    return f"AGY logged that its API quota is exhausted{_quota_reset_hint(log_text)}"


def agy_empty_output_reason(output: list[str], _cli_log_path: Path | None = None) -> str | None:
    evidence = "\n".join(output)
    if _is_subscription_limit_message([evidence]):
        return (
            "AGY exited without output because API quota exhausted (quota is exhausted)"
            f"{_quota_reset_hint(evidence)}; wait for quota reset and retry"
        )
    if _AUTH_PATTERN.search(evidence) and not _CHAINED_AUTH_SUCCEEDED_PATTERN.search(evidence):
        return (
            "AGY exited without output because its login failed (authentication required); "
            "run `agy` in a terminal and sign in, then retry"
        )
    if _PERMISSION_AUTO_DENY_PATTERN.search(evidence):
        return (
            "AGY exited without output because a tool's permission request was "
            "auto-denied in headless mode (no prompt is possible); re-run with "
            "--dangerously-skip-permissions or add the tool to the permissions.allow "
            "setting and retry"
        )
    if _MODEL_PATTERN.search(evidence):
        return (
            "AGY exited without output because the requested model is unavailable; "
            "run `agy models` and select a listed ID"
        )
    if _PRINT_MODE_TIMEOUT_PATTERN.search(evidence):
        return (
            "AGY exited without output because print-mode polling timed out before "
            "a result was printed; retry the invocation, and if this recurs check "
            "whether a tool permission is being auto-denied in headless mode"
        )
    return None
