from __future__ import annotations

import hashlib
import json
import threading
from typing import TYPE_CHECKING, Final, cast

from loguru import logger

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.mcp.explore._bounded_state import BoundedKeyValueStore
from ralph.project_policy import markers
from ralph.project_policy._findings import PolicyFinding
from ralph.visual.policy_facts import (
    DESIGN_SYSTEM_POLICY_RELPATH,
    capture_command_problem,
    declared_capture,
    design_target_problem,
    fact_named_in,
    parse_policy_facts,
)
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from ralph.mcp.tools.workspace._media_capture import MediaCaptureError
    from ralph.visual.capture_cell import CaptureCell
    from ralph.visual.capture_request import CaptureRequest
    from ralph.workspace.protocol import Workspace

_REASON_HEAD_CHARS: Final[int] = 100
_REASON_TAIL_CHARS: Final[int] = 400
_CAUSE_CHARS: Final[int] = 240
_NAMED_PICTURES: Final[int] = 3
_UNNAMED_PICTURE: Final[str] = "a picture an older version did not name"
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
    "and exit non-zero without a PNG when that state does not appear. When this round ends, "
    "Ralph Workflow takes one picture with the command and drops the finding if that works; "
    "until then the readiness check keeps listing it. If the command works and the page it is "
    "given does not exist, correct `design_target` instead. Raising a time limit, of the "
    "command or of its wait for the page, is no repair: it loosens a guard and the policy "
    "review refuses it. A page that is only slow is work for "
    "development, not for this round"
)


_WARNED_LOCK = threading.Lock()
_WARNED: BoundedKeyValueStore[tuple[str, str], bool] = BoundedKeyValueStore()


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


def record_capture_failure(
    workspace_root: Path, command: str, reason: str, *, cell: CaptureCell | None = None
) -> bool:
    policy = _read_text(workspace_root / DESIGN_SYSTEM_POLICY_RELPATH)
    if policy is None:
        return True
    record = workspace_root / markers.CAPTURE_FAILURE_REL_PATH
    payload = {
        "command": command,
        "picture": "" if cell is None else _picture_name(cell),
        "target": "" if cell is None else cell.target,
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


def report_capture_failure(
    workspace_root: Path, command: str, reason: str, *, cell: CaptureCell | None = None
) -> None:
    if record_capture_failure(workspace_root, command, reason, cell=cell):
        logger.warning(
            "visual-review blocked: {}. Development continues without captures. This is not "
            "repeated until the error or {} changes; the next start tries the command again "
            "before it reports it.",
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
    for key, missing in (("command", None), ("reason", None), ("picture", ""), ("target", "")):
        value = payload.get(key, missing)
        if not isinstance(value, str):
            return None
        fields[key] = value
    return fields


def _picture_name(cell: CaptureCell) -> str:
    return f"{cell.viewport.width}x{cell.viewport.height} {cell.theme} {cell.state}"


def _failed_pictures(text: str | None, declared: tuple[str, str]) -> dict[str, str] | None:
    try:
        raw: object = json.loads(text or "null")
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    payload = cast("dict[str, object]", raw)
    failed = payload.get("failed")
    if (payload.get("command"), payload.get("target")) != declared or not isinstance(failed, dict):
        return None
    pictures = cast("dict[str, object]", failed)
    return {name: reason for name, reason in pictures.items() if isinstance(reason, str)}


def _known_pictures(workspace: Workspace, declared: tuple[str, str]) -> dict[str, str] | None:
    if not workspace.exists(markers.CAPTURED_PICTURES_REL_PATH):
        return None
    try:
        text = workspace.read(markers.CAPTURED_PICTURES_REL_PATH)
    except (OSError, ValueError):
        return None
    return _failed_pictures(text, declared)


def _remember_pictures(
    workspace_root: Path, declared: tuple[str, str], failed: dict[str, str]
) -> bool:
    path = workspace_root / markers.CAPTURED_PICTURES_REL_PATH
    command, target = declared
    payload = {"command": command, "target": target, "failed": failed}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_if_changed(DEFAULT_FILE_BACKEND, path, json.dumps(payload, sort_keys=True))
    except OSError:
        return False
    forget_capture_failure(workspace_root)
    return True


def capture_failure_stands(workspace: Workspace, command: str, request: CaptureRequest) -> bool:
    record = _recorded(workspace)
    return (
        record is not None
        and record["command"] == command
        and record["target"] in ("", request.target)
    )


def _still_failed(
    workspace: Workspace, command: str, request: CaptureRequest, taken: Sequence[CaptureCell]
) -> dict[str, str]:
    known = dict(_known_pictures(workspace, (command, request.target)) or {})
    record = _recorded(workspace)
    if record is not None and capture_failure_stands(workspace, command, request):
        known.setdefault(record["picture"] or _UNNAMED_PICTURE, record["reason"])
    declared = {_picture_name(cell) for cell in request.matrix}
    waiting = declared - {_picture_name(cell) for cell in taken}
    return {
        name: reason
        for name, reason in known.items()
        if name in waiting or (name == _UNNAMED_PICTURE and waiting)
    }


def settle_captured_pictures(
    workspace_root: Path, command: str, request: CaptureRequest, taken: Sequence[CaptureCell]
) -> None:
    workspace = FsWorkspace(workspace_root)
    failed = _still_failed(workspace, command, request, taken)
    _remember_pictures(workspace_root, (command, request.target), failed)
    _forget_warnings(workspace_root)


def _forget_warnings(workspace_root: Path) -> None:
    with _WARNED_LOCK:
        for key in [key for key in _WARNED if key[0] == str(workspace_root)]:
            del _WARNED[key]


def _warn_once(workspace_root: Path, line: str) -> None:
    key = (str(workspace_root), line)
    with _WARNED_LOCK:
        if key in _WARNED:
            return
        _WARNED[key] = True
    logger.warning("{} This is not repeated until the reason changes.", line)


def settle_agents_pictures(
    workspace_root: Path,
    command: str,
    request: CaptureRequest,
    taken: Sequence[CaptureCell],
    failed: Mapping[str, str],
    *,
    some_are_new: bool,
) -> None:
    if not failed:
        if taken:
            settle_captured_pictures(workspace_root, command, request, taken)
        return
    if some_are_new:
        named = {
            _picture_name(cell): _excerpt(failed[cell.cell_id])
            for cell in request.matrix
            if cell.cell_id in failed
        }
        before = _still_failed(FsWorkspace(workspace_root), command, request, taken)
        if before.get(_UNNAMED_PICTURE) in named.values():
            del before[_UNNAMED_PICTURE]
        _remember_pictures(workspace_root, (command, request.target), {**before, **named})
    _warn_once(
        workspace_root,
        f"{len(failed)} of the {len(request.matrix)} pictures an agent asked for failed, the "
        f"first one: {_excerpt(next(iter(failed.values())))}. The agent was told.",
    )


def settle_failed_capture(
    workspace_root: Path,
    command: str,
    request: CaptureRequest,
    error: MediaCaptureError,
) -> None:
    if error.finished is None:
        logger.warning("visual-review blocked: {}", error)
        return
    workspace = FsWorkspace(workspace_root)
    declared = (command, request.target)
    known = _known_pictures(workspace, declared)
    taken = tuple(done.cell for done in error.finished.cells)
    cell = next((cell for cell in request.matrix if cell.cell_id == error.cell_id), None)
    if cell is not None and (taken or known is not None):
        picture = _picture_name(cell)
        reason = _excerpt(error.reason)
        failed = _still_failed(workspace, command, request, taken)
        if failed.get(_UNNAMED_PICTURE) == reason:
            del failed[_UNNAMED_PICTURE]
        if _remember_pictures(workspace_root, declared, {**failed, picture: reason}):
            if (known or {}).get(picture) != reason:
                logger.warning(
                    "visual-review incomplete: the picture {} failed: {}. The capture command has "
                    "taken pictures before, so this is no policy finding. The development prompt "
                    "names the picture until it succeeds; this warning is repeated only for "
                    "another reason.",
                    picture,
                    reason,
                )
            return
    if not error.returncode:
        _warn_once(
            workspace_root,
            f"visual-review blocked: {error.reason}. Ralph Workflow carries on without these "
            "pictures.",
        )
        return
    report_capture_failure(workspace_root, command, error.reason, cell=cell)


def _incomplete_notice(command: str, failed: dict[str, str]) -> str:
    if not failed:
        return ""
    named = "; ".join(
        f"{name}: {capture_failure_cause(reason).rstrip('.')}"
        for name, reason in list(failed.items())[:_NAMED_PICTURES]
    )
    rest = len(failed) - _NAMED_PICTURES
    more = f"; and {rest} more" if rest > 0 else ""
    count = "1 picture" if len(failed) == 1 else f"{len(failed)} pictures"
    return (
        f"Visual capture is incomplete, {count} failed: {named}{more}. The declared command "
        f"`{command}` has taken other pictures, so find out why this one fails, for "
        "example a page that is too slow. Ralph Workflow repeats this until the picture succeeds."
    )


def capture_failure_is_unproven(workspace: Workspace) -> bool:
    record = _recorded(workspace)
    if (
        record is None
        or not record["command"]
        or not workspace.exists(DESIGN_SYSTEM_POLICY_RELPATH)
    ):
        return False
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    return (
        design_target_problem(policy) is None
        and _known_pictures(workspace, declared_capture(policy)) is None
    )


def _command_failure_under(workspace: Workspace, policy: str) -> dict[str, str] | None:
    record = _recorded(workspace)
    if record is None or not record["command"] or record["command"] != declared_capture(policy)[0]:
        return None
    if _known_pictures(workspace, declared_capture(policy)) is not None:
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
    if failure is not None:
        return _block_notice(capture_failure_cause(failure["reason"]), "design_capture_command")
    try:
        facts = parse_policy_facts(policy)
    except ValueError:
        return ""
    declared = (facts.design_capture_command, facts.target)
    return _incomplete_notice(declared[0], _known_pictures(workspace, declared) or {})


def capture_failure_cause(reason: str) -> str:
    return (reason.strip().splitlines() or [_NO_REASON])[-1][-_CAUSE_CHARS:].strip()


def _block_notice(cause: str, fact: str) -> str:
    return (
        f"Visual capture is blocked: {cause.strip().rstrip('.')}. Correct the "
        f"`RALPH-FACT: {fact}:` line in `{DESIGN_SYSTEM_POLICY_RELPATH}` or what it names."
    )


def _for_target(target: str) -> str:
    return f"with the target `{target}` " if target else ""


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
                f"ran it {_for_target(record['target'])}for visual review: {record['reason']}"
            ),
            required_outcome=_REQUIRED_OUTCOME,
        )
    ]


__all__ = [
    "capture_block_notice",
    "capture_failure_cause",
    "capture_failure_is_unproven",
    "capture_failure_stands",
    "check_recorded_capture_failure",
    "forget_capture_failure",
    "record_capture_failure",
    "report_capture_failure",
    "settle_agents_pictures",
    "settle_captured_pictures",
    "settle_failed_capture",
]
