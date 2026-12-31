from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Final, cast

from loguru import logger

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.project_policy import markers
from ralph.project_policy._findings import PolicyFinding
from ralph.visual.policy_facts import (
    DESIGN_SYSTEM_POLICY_RELPATH,
    capture_command_problem,
    design_target_problem,
    fact_named_in,
)

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.workspace.protocol import Workspace

_REASON_HEAD_CHARS: Final[int] = 100
_REASON_TAIL_CHARS: Final[int] = 400
_CAUSE_CHARS: Final[int] = 240
_NO_REASON: Final[str] = "the capture command failed and gave no reason"
_REQUIRED_OUTCOME: Final[str] = (
    "make `design_capture_command` honour Ralph Workflow's capture contract: Ralph runs it once "
    "per viewport, theme and state, appends the design target as the last argument (or "
    "substitutes it for a literal `{target}` in the command), and passes the cell through "
    "RALPH_CAPTURE_TARGET, RALPH_CAPTURE_OUTPUT, RALPH_CAPTURE_VIEWPORT_WIDTH, "
    "RALPH_CAPTURE_VIEWPORT_HEIGHT, RALPH_CAPTURE_THEME and RALPH_CAPTURE_STATE; the command "
    "must accept that call and write the PNG to RALPH_CAPTURE_OUTPUT, so declare a wrapper "
    "that maps them onto the repository's own capture task. Ralph does not wait for the page: the "
    "command must wait until the page shows the requested state, write the PNG within 30 seconds, "
    "and exit non-zero without a PNG when that state does not appear"
)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def _excerpt(reason: str) -> str:
    if len(reason) <= _REASON_HEAD_CHARS + _REASON_TAIL_CHARS:
        return reason
    return f"{reason[:_REASON_HEAD_CHARS]} [...] {reason[-_REASON_TAIL_CHARS:]}"


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def record_capture_failure(workspace_root: Path, command: str, reason: str) -> bool:
    policy = _read_text(workspace_root / DESIGN_SYSTEM_POLICY_RELPATH)
    if policy is None:
        return True
    record = workspace_root / markers.CAPTURE_FAILURE_REL_PATH
    payload = {
        "command": command,
        "policy_sha256": _digest(policy),
        "reason": _excerpt(reason),
        "reason_sha256": _digest(reason),
    }
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        is_new = write_text_if_changed(
            DEFAULT_FILE_BACKEND, record, json.dumps(payload, sort_keys=True)
        )
        (workspace_root / markers.CACHE_REL_PATH).unlink(missing_ok=True)
    except OSError:
        return True
    return is_new


def report_capture_failure(workspace_root: Path, command: str, reason: str) -> None:
    if record_capture_failure(workspace_root, command, reason):
        logger.warning(
            "visual-review blocked: {}. Development continues without captures. This is not "
            "repeated until the error or {} changes; the policy check at the next start reports "
            "it.",
            _excerpt(reason),
            DESIGN_SYSTEM_POLICY_RELPATH,
        )


def forget_capture_failure(workspace_root: Path) -> None:
    try:
        (workspace_root / markers.CAPTURE_FAILURE_REL_PATH).unlink(missing_ok=True)
    except OSError:
        return


def _recorded(workspace: Workspace) -> dict[str, str] | None:
    if not workspace.exists(markers.CAPTURE_FAILURE_REL_PATH):
        return None
    try:
        raw: object = json.loads(workspace.read(markers.CAPTURE_FAILURE_REL_PATH))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    payload = cast("dict[str, object]", raw)
    fields: dict[str, str] = {}
    for key in ("command", "policy_sha256", "reason"):
        value = payload.get(key)
        if not isinstance(value, str):
            return None
        fields[key] = value
    return fields


def _command_failure_under(workspace: Workspace, policy: str) -> dict[str, str] | None:
    record = _recorded(workspace)
    if record is None or not record["command"] or _digest(policy) != record["policy_sha256"]:
        return None
    return record


def capture_block_notice(workspace: Workspace) -> str:
    if not workspace.exists(DESIGN_SYSTEM_POLICY_RELPATH):
        return ""
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    problem = capture_command_problem(policy)
    if problem is not None:
        return _block_notice(problem[:_CAUSE_CHARS], fact_named_in(problem))
    failure = _command_failure_under(workspace, policy)
    if failure is None:
        return ""
    reason_lines = failure["reason"].strip().splitlines() or [_NO_REASON]
    return _block_notice(reason_lines[-1][-_CAUSE_CHARS:], "design_capture_command")


def _block_notice(cause: str, fact: str) -> str:
    return (
        f"Visual capture is blocked: {cause.strip().rstrip('.')}. Correct the "
        f"`RALPH-FACT: {fact}:` line in `{DESIGN_SYSTEM_POLICY_RELPATH}` or what it names."
    )


def check_recorded_capture_failure(workspace: Workspace) -> list[PolicyFinding]:
    if not workspace.exists(DESIGN_SYSTEM_POLICY_RELPATH):
        return []
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    record = _command_failure_under(workspace, policy)
    if record is None or design_target_problem(policy) is not None:
        return []
    return [
        PolicyFinding(
            requirement_id=(
                f"{markers.ID_CMD_UNUSABLE}:design-system-policy.md:capture-command-rejected"
            ),
            path=DESIGN_SYSTEM_POLICY_RELPATH,
            missing_evidence=(
                f"the declared capture command `{record['command']}` failed when Ralph Workflow "
                f"ran it for visual review: {record['reason']}"
            ),
            required_outcome=_REQUIRED_OUTCOME,
        )
    ]


__all__ = [
    "capture_block_notice",
    "check_recorded_capture_failure",
    "forget_capture_failure",
    "record_capture_failure",
    "report_capture_failure",
]
