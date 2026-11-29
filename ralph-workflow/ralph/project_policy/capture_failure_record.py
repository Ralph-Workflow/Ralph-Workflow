from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Final, cast

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.project_policy import markers
from ralph.project_policy._findings import PolicyFinding
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.workspace.protocol import Workspace

_REASON_CHARS: Final[int] = 400
_REQUIRED_OUTCOME: Final[str] = (
    "make `design_capture_command` honour Ralph Workflow's capture contract: Ralph runs it once "
    "per viewport, theme and state, appends the design target as the last argument (or "
    "substitutes it for a literal `{target}` in the command), and passes the cell through "
    "RALPH_CAPTURE_TARGET, RALPH_CAPTURE_OUTPUT, RALPH_CAPTURE_VIEWPORT_WIDTH, "
    "RALPH_CAPTURE_VIEWPORT_HEIGHT, RALPH_CAPTURE_THEME and RALPH_CAPTURE_STATE; the command "
    "must accept that call and write the PNG to RALPH_CAPTURE_OUTPUT, so declare a wrapper "
    "that maps them onto the repository's own capture task"
)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def record_capture_failure(workspace_root: Path, command: str, reason: str) -> None:
    policy = _read_text(workspace_root / DESIGN_SYSTEM_POLICY_RELPATH)
    if policy is None:
        return
    record = workspace_root / markers.CAPTURE_FAILURE_REL_PATH
    payload = {
        "command": command,
        "policy_sha256": _digest(policy),
        "reason": reason[:_REASON_CHARS],
    }
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        write_text_if_changed(DEFAULT_FILE_BACKEND, record, json.dumps(payload, sort_keys=True))
        (workspace_root / markers.CACHE_REL_PATH).unlink(missing_ok=True)
    except OSError:
        return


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


def check_recorded_capture_failure(workspace: Workspace) -> list[PolicyFinding]:
    record = _recorded(workspace)
    if record is None or not workspace.exists(DESIGN_SYSTEM_POLICY_RELPATH):
        return []
    if _digest(workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)) != record["policy_sha256"]:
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
    "check_recorded_capture_failure",
    "forget_capture_failure",
    "record_capture_failure",
]
