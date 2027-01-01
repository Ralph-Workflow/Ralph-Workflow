from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import re
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable

from loguru import logger

from ralph._typed_attrs import read_attr
from ralph.mcp.artifacts.canonical_submit import check_fallback_artifact, fallback_artifact_path
from ralph.mcp.artifacts.completion_receipts import artifact_receipt_present, refused_declaration_id
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.mcp.artifacts.markdown import MarkdownArtifactError
from ralph.mcp.artifacts.md_draft_io import (
    is_newer,
    md_draft_path,
    unsubmitted_draft_divergence,
)
from ralph.mcp.artifacts.policy_outcomes import is_policy_approved
from ralph.mcp.artifacts.resolver_summaries import (
    ACCEPTED,
    POSTPONED,
    REFUSED,
    ResolverSummary,
    keep_resolver_summary,
)
from ralph.mcp.artifacts.state_db import RunStateDB
from ralph.mcp.multimodal import ImageContent
from ralph.mcp.tools._exec_child_env import env_seen_by_commands
from ralph.mcp.tools._shown_diagnostics import shown_diagnostics
from ralph.mcp.tools._validation_retry_hints import (
    clear_validation_retry_hint,
    validation_retry_hint_file,
)
from ralph.mcp.tools.client_tool_names import connected_client_prefix
from ralph.mcp.tools.names import (
    DECLARE_COMPLETE_TOOL,
    DISCARD_MD_DRAFT_TOOL,
    FINALIZE_MD_ARTIFACT_TOOL,
    SUBMIT_MD_ARTIFACT_TOOL,
)
from ralph.mcp.tools.running_subagents import running_subagents_notice
from ralph.policy.resolution_names import RESOLUTION_DRAIN_NAME

from .capability_denied_error import CapabilityDeniedError
from .coordination_session_like import CoordinationSessionLike
from .invalid_params_error import InvalidParamsError
from .tool_content import ToolContent
from .tool_error import ToolError
from .tool_result import ContentBlock, ToolResult
from .workspace_like import WorkspaceLike

if TYPE_CHECKING:
    from collections.abc import Callable

RUN_REPORT_PROGRESS_CAPABILITY = "run.report_progress"
ARTIFACT_SUBMIT_CAPABILITY = "artifact.submit"
ARTIFACT_PLAN_WRITE_CAPABILITY = "artifact.plan_write"
ENV_READ_CAPABILITY = "env.read"
COMPLETION_SENTINEL_RELPATHFMT = ".agent/completion_seen_{run_id}.json"

_BROKER_SECRET_ENV_NAMES: frozenset[str] = frozenset(
    {
        "RALPH_BROKER_SECRET",
        "RALPH_MCP_ACTIVITY_RELAY_ENDPOINT",
        "RALPH_MCP_ACTIVITY_RELAY_CREDENTIAL",
    }
)

_REFUSALS_BEFORE_STOP: Final[int] = 3

_BROKER_SECRET_DENIED_TEXT = "[redacted: broker-owned secret]"


def _timestamp() -> int:
    return int(time.time())


def _parameter_as_string(params: dict[str, object], name: str) -> str:
    value = params.get(name)
    if not isinstance(value, str):
        raise InvalidParamsError(f"Missing '{name}' parameter")
    return value


def _is_approved(outcome: object) -> bool:
    return is_policy_approved(outcome)


def _serialize_payload(payload: object) -> str:
    try:
        return json.dumps(payload, ensure_ascii=False)
    except TypeError:
        return str(payload)
    except ValueError:
        return str(payload)


def _write_completion_sentinel(
    workspace: WorkspaceLike | None,
    run_id: str,
    *,
    _write_fn: Callable[[str, str], None] | None = None,
    sentinel_hmac: str | None = None,
) -> bool:
    if workspace is None:
        return False
    sentinel_payload: dict[str, str] = {"run_id": run_id}
    if sentinel_hmac is not None:
        digest = hmac.new(
            sentinel_hmac.encode(),
            run_id.encode(),
            hashlib.sha256,
        ).hexdigest()
        sentinel_payload["hmac"] = digest
    payload = json.dumps(sentinel_payload, ensure_ascii=False)
    if _write_fn is not None:
        try:
            sentinel_relpath = COMPLETION_SENTINEL_RELPATHFMT.format(run_id=run_id)
            sentinel_abspath = workspace.absolute_path(sentinel_relpath)
        except (OSError, RuntimeError, ValueError, KeyError, AttributeError):
            sentinel_abspath = f".agent/completion_seen_{run_id}.json"
        _write_fn(sentinel_abspath, payload)
        return True

    root_value: object | None = read_attr(workspace, "root", None)
    if not isinstance(root_value, Path):
        return False

    db_written = False
    db: RunStateDB | None = None
    try:
        db = RunStateDB(root_value)
    except (OSError, RuntimeError, sqlite3.Error):
        db = None
    if db is not None:
        try:
            hmac_hex_value: str | None = sentinel_payload.get("hmac")
            db.upsert_completion_sentinel(run_id, hmac_hex_value)
            db_written = True
        except (OSError, RuntimeError, sqlite3.Error):
            pass
        finally:
            with contextlib.suppress(OSError, RuntimeError, sqlite3.Error):
                db.close()

    if db_written:
        return True

    return _write_legacy_sentinel_fallback(root_value, run_id, payload)


def _write_legacy_sentinel_fallback(workspace_root: Path, run_id: str, payload: str) -> bool:
    sentinel_path = workspace_root / COMPLETION_SENTINEL_RELPATHFMT.format(run_id=run_id)
    try:
        sentinel_path.parent.mkdir(parents=True, exist_ok=True)
        write_text_if_changed(DEFAULT_FILE_BACKEND, sentinel_path, payload, encoding="utf-8")
    except OSError:
        try:
            return sentinel_path.read_text(encoding="utf-8") == payload
        except (OSError, UnicodeDecodeError):
            return False
    return True


PROGRESS_PIPELINE_MARKER = "[Progress event emitted to pipeline]"


def format_progress_text(status: str, note: str, timestamp: int) -> str:
    return (
        f"Progress reported: status='{status}', note='{note}', timestamp={timestamp}\n"
        f"{PROGRESS_PIPELINE_MARKER}"
    )


def require_capability(session: CoordinationSessionLike, capability: str, action: str) -> None:
    outcome = session.check_capability(capability)
    if _is_approved(outcome):
        return

    raise CapabilityDeniedError(f"{action} requires capability '{capability}': {outcome!r}")


def handle_report_progress(
    session: CoordinationSessionLike,
    _workspace: WorkspaceLike,
    params: dict[str, object],
    *,
    now_fn: Callable[[], int] = _timestamp,
) -> ToolResult:
    require_capability(session, RUN_REPORT_PROGRESS_CAPABILITY, "Progress reporting")
    status = _parameter_as_string(params, "status")
    note_value = params.get("note", "")
    note = note_value if isinstance(note_value, str) else ""
    return ToolResult(
        content=[ToolContent.text_content(format_progress_text(status, note, now_fn()))],
        is_error=False,
    )


def handle_declare_complete(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    params: dict[str, object],
    *,
    now_fn: Callable[[], int] = _timestamp,
) -> ToolResult:
    require_capability(session, ARTIFACT_SUBMIT_CAPABILITY, "Task completion")
    summary_value = params.get("summary", "No summary provided")
    summary = summary_value if isinstance(summary_value, str) else "No summary provided"
    partial_reason_value = params.get("partial_reason")
    partial_reason = partial_reason_value if isinstance(partial_reason_value, str) else None
    fallback = _valid_fallback(session, workspace)
    refusal = _why_not_complete(session, workspace, fallback)
    if refusal is not None:
        outcome, reason = refusal
        _keep_conflict_summary(session, workspace, (summary_value, partial_reason), outcome)
        return _refused_completion(session, workspace, reason)
    broker_secret: str | None = session.broker_secret
    sentinel_written = _write_completion_sentinel(
        workspace, session.run_id, sentinel_hmac=broker_secret
    )
    _keep_conflict_summary(
        session,
        workspace,
        (summary_value, partial_reason),
        ACCEPTED if sentinel_written else REFUSED,
    )
    if not sentinel_written:
        error_message = (
            "Task completion rejected: durable completion sentinel could "
            "not be persisted (neither the RunStateDB row nor the legacy "
            f".agent/completion_seen_<run_id>.json file was written). "
            f"session_id={session.session_id}, run_id={session.run_id}"
        )
        return ToolResult(
            content=[ToolContent.text_content(error_message)],
            is_error=True,
        )
    if fallback is not None:
        clear_validation_retry_hint(session, workspace, None)
    message = (
        "Task declared complete: "
        f"session_id={session.session_id}, summary='{_quotable_summary(summary)}', "
        + (f"partial_reason='{_quotable_summary(partial_reason)}', " if partial_reason else "")
        + f"timestamp={now_fn()}\n"
        "[Completion event emitted to pipeline]"
    )
    return ToolResult(content=[ToolContent.text_content(message)], is_error=False)


def _why_not_complete(
    session: CoordinationSessionLike, workspace: WorkspaceLike, fallback: Path | None
) -> tuple[str, str] | None:
    from ralph.recovery.retry_prompt import (
        VALIDATION_FAILURE_BANNER,
    )

    retry_hint_path = (
        validation_retry_hint_file(session, workspace) if workspace is not None else None
    )
    missing_artifact = _missing_artifact_message(session, workspace)
    if (
        retry_hint_path is not None
        and retry_hint_path.exists()
        and not (fallback is not None and is_newer(fallback, retry_hint_path))
    ):
        retry_hint = retry_hint_path.read_text(encoding="utf-8")
        return REFUSED, (
            f"{VALIDATION_FAILURE_BANNER}\n"
            f"{retry_hint}\n"
            "The completion gate will re-validate the submitted artifact."
            + (f"\n{missing_artifact}" if missing_artifact else "")
        )
    refused = (
        missing_artifact
        or _unsubmitted_draft_message(session, workspace, fallback)
        or _early_size_notice(session, workspace)
    )
    if refused is not None:
        return REFUSED, refused
    still_running = _still_running_notice(session, workspace)
    return None if still_running is None else (POSTPONED, still_running)


_SIZE_NOTICE_TOLD_TO = Path(".agent/tmp/size_notice_told_to")
_SUBAGENTS_NOTICE_TOLD_TO = Path(".agent/tmp/subagents_notice_told_to")


def _early_size_notice(session: CoordinationSessionLike, workspace: WorkspaceLike) -> str | None:
    limit: object = read_attr(session, "reviewed_binary_size_limit", None)
    root: object = read_attr(workspace, "root", None)
    if not isinstance(limit, int) or not isinstance(root, Path):
        return None
    from ralph.phases.oversized_binary_notice import oversized_binary_notice

    told = root / _SIZE_NOTICE_TOLD_TO
    try:
        if _told_before(told, session):
            return None
        notice = oversized_binary_notice(root, limit)
        if notice is None:
            return None
        _remember_told(told, session)
    except OSError:
        return None
    return notice


def _still_running_notice(session: CoordinationSessionLike, workspace: WorkspaceLike) -> str | None:
    root: object = read_attr(workspace, "root", None)
    notice = running_subagents_notice()
    if notice is None or not isinstance(root, Path):
        return None
    told = root / _SUBAGENTS_NOTICE_TOLD_TO
    try:
        if _told_before(told, session):
            return None
        _remember_told(told, session)
    except OSError:
        return None
    return notice


def _told_before(told: Path, session: CoordinationSessionLike) -> bool:
    return told.is_file() and told.read_bytes() == session.session_id.encode()


def _remember_told(told: Path, session: CoordinationSessionLike) -> None:
    told.parent.mkdir(parents=True, exist_ok=True)
    write_text_if_changed(DEFAULT_FILE_BACKEND, told, session.session_id)


def _keep_conflict_summary(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    texts: tuple[object, ...],
    outcome: str,
) -> None:
    root: object = read_attr(workspace, "root", None)
    if read_attr(session, "drain", None) != RESOLUTION_DRAIN_NAME or not isinstance(root, Path):
        return
    told = [text for text in texts if isinstance(text, str) and text.strip()]
    if told:
        keep_resolver_summary(root, ResolverSummary("\n".join(told), outcome))


@runtime_checkable
class _CountsRefusals(Protocol):
    refused_completions: int


def _refused_completion(
    session: CoordinationSessionLike, workspace: WorkspaceLike, reason: str
) -> ToolResult:
    if not _write_completion_sentinel(
        workspace, refused_declaration_id(session.run_id), sentinel_hmac=session.broker_secret
    ):
        logger.warning(
            "MCP server: could not note a refused declare_complete of run {}. If the agent ends "
            "without declaring again, a valid result file will not complete its task",
            session.run_id,
        )
    if not isinstance(session, _CountsRefusals):
        return ToolResult(content=[ToolContent.text_content(reason)], is_error=True)
    if session.refused_completions < _REFUSALS_BEFORE_STOP:
        session.refused_completions += 1
        return ToolResult(content=[ToolContent.text_content(reason)], is_error=True)
    session.refused_completions = 0
    return ToolResult(
        content=[
            ToolContent.text_content(
                f"{reason}\n"
                f"{_REFUSALS_BEFORE_STOP} earlier declarations in this session were refused too. If "
                "you have already tried this and cannot do it, stop now and end your turn without "
                "further tool calls. Ralph Workflow then checks this attempt and decides whether "
                "to start another one."
            )
        ],
        is_error=False,
    )


def _valid_fallback(session: CoordinationSessionLike, workspace: WorkspaceLike) -> Path | None:
    artifact_type: object = read_attr(session, "required_artifact_type", None)
    root: object = read_attr(workspace, "root", None)
    if not isinstance(artifact_type, str) or not isinstance(root, Path):
        return None
    path = fallback_artifact_path(root, artifact_type)
    if not path.exists() or artifact_receipt_present(
        root, session.run_id, artifact_type, receipt_secret=session.broker_secret
    ):
        return None
    try:
        check_fallback_artifact(root, artifact_type)
    except (OSError, ValueError):
        return None
    return path


_FOR_A_SUBAGENT: Final = (
    "If another agent started you for a part of the work, submit nothing and do not declare "
    "completion: end with your answer to that agent.\n"
)


def _unsubmitted_draft_message(
    session: CoordinationSessionLike, workspace: WorkspaceLike, fallback: Path | None
) -> str | None:
    artifact_type: object = read_attr(session, "required_artifact_type", None)
    root: object = read_attr(workspace, "root", None)
    if not isinstance(artifact_type, str) or not isinstance(root, Path):
        return None
    draft = md_draft_path(root / ".agent" / "artifacts", artifact_type)
    if fallback is not None and is_newer(fallback, draft):
        return None
    result = fallback or draft.with_name(f"{artifact_type}.md")
    if unsubmitted_draft_divergence(draft.parent, artifact_type, result) is None:
        return None
    prefix = connected_client_prefix()
    shown_result = result.relative_to(root).as_posix()
    return (
        f"{_FOR_A_SUBAGENT}"
        f"Task not complete: the draft {_with_time(draft, root)} was never submitted and differs "
        f"from the result {_with_time(result, root)}. Such a draft keeps the task open.\n"
        "Next: decide which of the two is right.\n"
        "- The draft: call "
        f"`{FINALIZE_MD_ARTIFACT_TOOL.with_prefix(tool_name_prefix=prefix)}` with artifact_type "
        f"'{artifact_type}'.\n"
        "- The result: call "
        f"`{DISCARD_MD_DRAFT_TOOL.with_prefix(tool_name_prefix=prefix)}` with artifact_type "
        f"'{artifact_type}'"
        + (f", or write `{shown_result}` again in one step" if fallback is not None else "")
        + f".\nThen call `{DECLARE_COMPLETE_TOOL.with_prefix(tool_name_prefix=prefix)}` again."
    )


def _with_time(path: Path, root: Path) -> str:
    written = datetime.fromtimestamp(path.stat().st_mtime, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    return f"`{path.relative_to(root).as_posix()}` (written {written})"


def _fallback_fault(root: Path, artifact_type: str) -> str | None:
    try:
        check_fallback_artifact(root, artifact_type)
    except MarkdownArtifactError as exc:
        return "\n".join(
            f"- {item.rule_id}, line {item.line}: {item.message}"
            for item in shown_diagnostics(exc.diagnostics)
        )
    except (OSError, ValueError) as exc:
        return f"- {exc.strerror if isinstance(exc, OSError) else exc}"
    return None


def _missing_artifact_message(
    session: CoordinationSessionLike, workspace: WorkspaceLike
) -> str | None:
    artifact_type: object = read_attr(session, "required_artifact_type", None)
    root: object = read_attr(workspace, "root", None)
    if not isinstance(artifact_type, str) or not isinstance(root, Path):
        return None
    fallback = fallback_artifact_path(root, artifact_type)
    shown_fallback = fallback.relative_to(root).as_posix()
    written = fallback.exists()
    fault = _fallback_fault(root, artifact_type) if written else None
    if (written and fault is None) or artifact_receipt_present(
        root, session.run_id, artifact_type, receipt_secret=session.broker_secret
    ):
        return None
    state = (
        f"'{artifact_type}' has not been submitted. Checking or staging it does not submit it."
        if fault is None
        else f"`{shown_fallback}` is not a valid '{artifact_type}':\n{fault}"
    )
    prefix = connected_client_prefix()
    return (
        f"{_FOR_A_SUBAGENT}"
        f"Task not complete: {state}\n"
        f"Next: call `{SUBMIT_MD_ARTIFACT_TOOL.with_prefix(tool_name_prefix=prefix)}` with "
        f"artifact_type '{artifact_type}' and the whole document, then call "
        f"`{DECLARE_COMPLETE_TOOL.with_prefix(tool_name_prefix=prefix)}` again.\n"
        "If that tool is not available to you or keeps failing, write the whole document in one "
        f"step to `{shown_fallback}`, because it can be accepted as soon as it is valid. If you can rename "
        f"files, write it to `{shown_fallback}.part` first and then rename it. Then call "
        f"`{DECLARE_COMPLETE_TOOL.with_prefix(tool_name_prefix=prefix)}` again."
    )


def _quotable_summary(summary: str) -> str:
    flattened = _CONTROL_RUN.sub(" ", summary)
    return flattened.replace("'", '"')


_CONTROL_RUN = re.compile(r"[\x00-\x1f\x7f]+")


def format_coordination_text(
    action: str,
    session_id: str,
    timestamp: int,
    work_unit_id: str | None,
    payload: object | None,
) -> str:
    message = (
        f"Coordination action '{action}' processed: session_id={session_id}, timestamp={timestamp}"
    )
    if work_unit_id is not None:
        message = f"{message}, work_unit_id={work_unit_id}"
    if payload is not None:
        message = f"{message}, payload={_serialize_payload(payload)}"
    return f"{message}\n[Coordination event emitted to pipeline]"


def handle_coordinate(
    session: CoordinationSessionLike,
    _workspace: WorkspaceLike,
    params: dict[str, object],
    *,
    now_fn: Callable[[], int] = _timestamp,
) -> ToolResult:
    require_capability(session, ARTIFACT_PLAN_WRITE_CAPABILITY, "Workspace coordination")
    action = _parameter_as_string(params, "action")
    work_unit_value = params.get("work_unit_id")
    work_unit_id = work_unit_value if isinstance(work_unit_value, str) else None
    payload = params.get("payload")
    message = format_coordination_text(
        action=action,
        session_id=session.session_id,
        timestamp=now_fn(),
        work_unit_id=work_unit_id,
        payload=payload,
    )
    return ToolResult(content=[ToolContent.text_content(message)], is_error=False)


def handle_read_env(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    params: dict[str, object],
    *,
    env: dict[str, str] | None = None,
) -> ToolResult:
    require_capability(session, ENV_READ_CAPABILITY, "Environment variable read")
    name = _parameter_as_string(params, "name")
    seen = env_seen_by_commands(Path(workspace.absolute_path(""))) if env is None else env
    value = read_env_value(seen, name)
    return ToolResult(
        content=[ToolContent.text_content(f"{name}={value}")],
        is_error=False,
    )


def read_env_value(env: dict[str, str], name: str) -> str:
    if name in _BROKER_SECRET_ENV_NAMES:
        return _BROKER_SECRET_DENIED_TEXT
    return env.get(name, "[not found]")


__all__ = [
    "ARTIFACT_PLAN_WRITE_CAPABILITY",
    "ARTIFACT_SUBMIT_CAPABILITY",
    "ENV_READ_CAPABILITY",
    "PROGRESS_PIPELINE_MARKER",
    "RUN_REPORT_PROGRESS_CAPABILITY",
    "CapabilityDeniedError",
    "ContentBlock",
    "CoordinationSessionLike",
    "ImageContent",
    "InvalidParamsError",
    "ToolContent",
    "ToolError",
    "ToolResult",
    "WorkspaceLike",
    "format_coordination_text",
    "format_progress_text",
    "handle_coordinate",
    "handle_declare_complete",
    "handle_read_env",
    "handle_report_progress",
    "require_capability",
]
