from __future__ import annotations

import hashlib
import time
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.mcp.tools.workspace import has_media_copy
from ralph.project_policy import markers
from ralph.visual.capture_lifecycle import (
    MANIFEST_DIR_RELPATH,
    BaselineStorageError,
    CaptureLifecycle,
    compute_matrix_key,
)
from ralph.visual.development_start import (
    DEVELOPMENT_START_PATH,
    DevelopmentStart,
    load_development_start,
    save_development_start,
)
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH, parse_policy_facts

if TYPE_CHECKING:
    from ralph.visual.capture_lifecycle import RetainedBaselineCell
    from ralph.workspace.protocol import Workspace

_CYCLE: Final = "development"
_HEADING: Final = "## BEFORE PICTURES"
_PLAN: Final = ".agent/PLAN.md"
_COMMIT_CHARS: Final = 12
_GAP_CHARS: Final = 200
_PLAN_CHARS: Final = 17
_UNFINISHED: Final = (
    "the capture before the first development run did not finish, or its pictures were deleted"
)
_UNKNOWN_START: Final = "Ralph has no record of whether development had already started"
_PARALLEL: Final = "development started in parallel work units, for which Ralph takes none"

_WITHOUT_A_PICTURE: Final = (
    "Where there is no before picture, review the current pictures against the plan and the "
    "design intent alone, and say in your result that no before picture was available. Never "
    "use a picture of the current page as `before`, and submit no `design_verdict` for such a "
    "review, because it needs before handles. A missing before picture is Ralph's gap, not a "
    "fault in the work: it is no reason to report `blocked`, `partial`, `failed` or "
    "`request_changes`."
)


def before_set_lifecycle(workspace_root: Path, set_id: str) -> CaptureLifecycle:
    return CaptureLifecycle(workspace_root, run_id=set_id, cycle_id=_CYCLE)


def _plan_id(workspace_root: Path) -> str:
    try:
        plan = (workspace_root / _PLAN).read_bytes()
    except OSError:
        return ""
    return f"plan-{hashlib.sha256(plan).hexdigest()[:32]}"


def _set_files(workspace_root: Path) -> list[Path]:
    directory = workspace_root / MANIFEST_DIR_RELPATH
    return [] if directory.is_symlink() else list(directory.glob("*.json"))


def _begin(workspace_root: Path, start: DevelopmentStart) -> None:
    save_development_start(workspace_root, start)
    for path in _set_files(workspace_root):
        with suppress(OSError):
            path.unlink()


def begin_development(
    workspace_root: Path, *, commit: str, already_begun: bool = False, parallel: bool = False
) -> str | None:
    plan = _plan_id(workspace_root)
    try:
        last = load_development_start(workspace_root)
        if (
            last is not None
            and not last.capturing
            and not (last.finished and (not plan or plan != last.plan))
        ):
            return None
        unknown = last is None and (
            already_begun
            or bool(_set_files(workspace_root))
            or (workspace_root / markers.CAPTURE_FAILURE_REL_PATH).exists()
        )
        gap = _UNKNOWN_START if unknown else _PARALLEL if parallel else _UNFINISHED
        start = DevelopmentStart(plan=plan, commit=commit, gap=gap)
        _begin(workspace_root, start)
    except (OSError, ValueError) as exc:
        logger.warning("The start of development could not be recorded: {}", exc)
        return None
    return None if unknown or parallel else start.set_id


def before_capture_begins(workspace_root: Path) -> None:
    try:
        start = load_development_start(workspace_root)
        if start is not None:
            save_development_start(workspace_root, replace(start, capturing=True))
    except (OSError, ValueError) as exc:
        logger.warning("The start of the before capture could not be recorded: {}", exc)


def development_agent_starts(workspace_root: Path) -> None:
    try:
        start = load_development_start(workspace_root)
        if start is not None and start.capturing:
            save_development_start(workspace_root, replace(start, capturing=False))
    except ValueError as exc:
        logger.warning("The record of the development start cannot be read: {}", exc)
    except OSError as exc:
        logger.warning("The start of the development agent could not be recorded: {}", exc)
        with suppress(OSError):
            (workspace_root / DEVELOPMENT_START_PATH).unlink()


def explain_missing_before_set(workspace_root: Path, cause: str) -> None:
    last_line = (cause.strip().splitlines() or ["no reason given"])[-1]
    gap = f"before the first development run they could not be taken: {last_line[-_GAP_CHARS:]}"
    try:
        start = load_development_start(workspace_root)
        if start is not None:
            save_development_start(workspace_root, replace(start, gap=gap))
    except (OSError, ValueError) as exc:
        logger.warning("The missing before pictures could not be explained: {}", exc)


def finish_development(workspace_root: Path) -> None:
    try:
        start = load_development_start(workspace_root)
    except ValueError:
        start = None
    try:
        if start is None:
            plan = _plan_id(workspace_root)
            _begin(workspace_root, DevelopmentStart(plan, "", _UNKNOWN_START, finished=True))
        else:
            save_development_start(workspace_root, replace(start, finished=True))
    except OSError as exc:
        logger.warning("The end of development could not be recorded: {}", exc)


def _declared_page(workspace: Workspace) -> tuple[str, str] | None:
    try:
        facts = parse_policy_facts(workspace.read(DESIGN_SYSTEM_POLICY_RELPATH))
        return facts.target, compute_matrix_key(
            viewports=facts.viewports, themes=facts.themes, states=facts.states
        )
    except (OSError, ValueError):
        return None


def _picture_name(cell: RetainedBaselineCell) -> str:
    return f"{cell.viewport_width}x{cell.viewport_height}, {cell.theme}, {cell.state}"


def _missing_notice(what: str, why: str) -> str:
    return (
        f"{_HEADING}\n\nRalph has no before pictures of {what} for this plan: "
        f"{why.rstrip('.')}. It takes none later, because they would already show work of this "
        f"plan.\n\n{_WITHOUT_A_PICTURE}"
    )


def before_set_notice(workspace: Workspace) -> str:
    page = _declared_page(workspace)
    if page is None:
        return ""
    target, matrix_key = page
    root = Path(workspace.absolute_path("."))
    any_page = f"`{target}` or any other page"
    try:
        start = load_development_start(root)
        if start is None:
            return _missing_notice(any_page, _UNKNOWN_START)
        lifecycle = before_set_lifecycle(root, start.set_id)
        entry = lifecycle.retained_entry(target=target, matrix_key=matrix_key)
        retained = lifecycle.retained_targets()
    except (ValueError, BaselineStorageError) as exc:
        logger.warning("The before pictures cannot be read: {}", exc)
        return _missing_notice(any_page, "the file that lists them cannot be read")
    shown = [cell for cell in entry.cells if has_media_copy(workspace, cell.uri)] if entry else []
    if entry is None and retained:
        return _missing_notice(
            f"`{target}` as the design policy declares it now",
            "its page, viewports, themes or states changed after development started; the "
            f"pictures taken then show `{retained[-1]}` in the old setting",
        )
    if entry is None or not shown:
        return _missing_notice(any_page, start.gap if entry is None else "their files are gone")
    taken = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(entry.captured_at_unix))
    commit = f"`{entry.commit[:_COMMIT_CHARS]}`" if entry.commit else "unknown"
    gone = len(entry.cells) - len(shown)
    lines = [
        _HEADING,
        "",
        f"Ralph captured `{target}` at {taken}; HEAD was {commit}. Work done before then, "
        "committed or not, already shows in these pictures. There is no before picture of any "
        "other page.",
        "",
        f"Baseline run id `{entry.capture_run_id}`, matrix key `{matrix_key}`, baseline file "
        f"`{MANIFEST_DIR_RELPATH}/{start.set_id}.json`. To see a picture, give its handle "
        "to the `read_media` tool as `path`:",
        "",
        *(f"- {_picture_name(cell)}: `{cell.uri}`" for cell in shown),
        "",
    ]
    if start.plan != _plan_id(root):
        lines += [
            f"They were taken for an earlier plan (`{start.plan[:_PLAN_CHARS] or 'unnamed'}`) at "
            f"commit {commit}. The current plan replaced it before its work was finished, so "
            "the page can also differ from these pictures through work done for that plan.",
            "",
        ]
    if gone:
        lines += [
            f"{gone} of the {len(entry.cells)} before pictures can no longer be opened and are "
            "left out.",
            "",
        ]
    return "\n".join([*lines, _WITHOUT_A_PICTURE])


def add_before_set_notice(workspace: Workspace, prompt_path: str) -> None:
    notice = before_set_notice(workspace)
    if not notice:
        return
    try:
        prompt = workspace.read(prompt_path)
        workspace.write(prompt_path, f"{prompt.rstrip()}\n\n{notice}\n")
    except (OSError, ValueError) as exc:
        logger.warning("The before pictures could not be named in the prompt: {}", exc)


__all__ = [
    "add_before_set_notice",
    "before_capture_begins",
    "before_set_lifecycle",
    "before_set_notice",
    "begin_development",
    "development_agent_starts",
    "explain_missing_before_set",
    "finish_development",
]
