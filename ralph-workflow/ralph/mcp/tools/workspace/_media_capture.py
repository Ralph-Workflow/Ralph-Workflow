from __future__ import annotations

import hashlib
import json
import math
import shlex
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

from ralph.executor._process_result import ProcessResult
from ralph.executor._process_run_options import ProcessRunOptions
from ralph.executor.process import TIMEOUT_EXIT_CODE, run_process
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.multimodal._media_entry_extras import MediaEntryExtras
from ralph.mcp.multimodal._resource_link import capture_identity
from ralph.mcp.multimodal.pictured_project import pictured_project
from ralph.mcp.multimodal.resources import (
    MediaManifest,
    build_media_uri,
    new_artifact_id,
)
from ralph.mcp.server._wire_ledger import WireLedgerIOError, append_wire_record
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client
from ralph.mcp.tools.reply_budget import reply_budget_seconds
from ralph.mcp.tools.workspace._capture_output import CaptureOutputFolder
from ralph.mcp.tools.workspace._media_io import (
    BEFORE_SET,
    persist_media_registry_rows,
    write_durable_media_cache,
)
from ralph.mcp.tools.workspace._media_session import _workspace_artifact_loader
from ralph.mcp.tools.workspace.capture_in_steps import CaptureInSteps
from ralph.mcp.tools.workspace.unfinished_capture import UnfinishedCapture, project_state
from ralph.timeout_defaults import EXEC_SOFT_REPLY_BUDGET_MS
from ralph.visual.capture_request import CaptureRequest
from ralph.visual.policy_facts import (
    MAX_CAPTURE_COMMAND_TOKENS,
    declared_capture,
    parse_policy_facts,
)

_CAPTURE_POLICY_RELPATH: str = "docs/ralph-workflow-policy/design-system-policy.md"

if TYPE_CHECKING:
    from ralph.mcp.tools.coordination import CoordinationSessionLike
    from ralph.visual.capture_cell import CaptureCell
    from ralph.workspace.protocol import Workspace


DEFAULT_PER_CELL_TIMEOUT_SECONDS: float = 30.0

DEFAULT_OUTPUT_DIR_RELPATH: str = ".agent/tmp/visual-captures"

_PNG_SIGNATURE: bytes = b"\x89PNG\r\n\x1a\n"

_PNG_HEADER_SIZE: int = 24

_NAMED_PICTURES: int = 20

_SECONDS_WITH_A_FAILURE: Final = EXEC_SOFT_REPLY_BUDGET_MS / 1000

_TARGET_PLACEHOLDER: str = "{target}"

_CAPTURE_OUTPUT_ENV: str = "RALPH_CAPTURE_OUTPUT"
_CAPTURE_TARGET_ENV: str = "RALPH_CAPTURE_TARGET"
_CAPTURE_VIEWPORT_ENV: str = "RALPH_CAPTURE_VIEWPORT"
_CAPTURE_VIEWPORT_WIDTH_ENV: str = "RALPH_CAPTURE_VIEWPORT_WIDTH"
_CAPTURE_VIEWPORT_HEIGHT_ENV: str = "RALPH_CAPTURE_VIEWPORT_HEIGHT"
_CAPTURE_THEME_ENV: str = "RALPH_CAPTURE_THEME"
_CAPTURE_STATE_ENV: str = "RALPH_CAPTURE_STATE"
_CAPTURE_CELL_ID_ENV: str = "RALPH_CAPTURE_CELL_ID"


class MediaCaptureError(RuntimeError):
    __slots__ = ("cell_id", "failed_later", "finished", "reason", "returncode", "target")

    def __init__(
        self,
        *,
        target: str,
        cell_id: str,
        reason: str,
        returncode: int | None = None,
        finished: MediaCaptureResult | None = None,
    ) -> None:
        self.target = target
        self.cell_id = cell_id
        self.reason = reason
        self.returncode = returncode
        self.finished = finished
        self.failed_later: tuple[MediaCaptureError, ...] = ()
        super().__init__(reason)


class _ExecutorLike(Protocol):
    def __call__(
        self,
        command: str,
        args: Sequence[str] = (),
        *,
        options: ProcessRunOptions | None = None,
    ) -> object: ...


@dataclass(frozen=True)
class _MediaCaptureCellResult:
    cell: CaptureCell
    artifact_id: str
    uri: str
    sha256: str
    size_bytes: int
    width: int | None
    height: int | None
    output_path: str
    taken_at: str


_MediaCaptureCellResult.__name__ = "MediaCaptureCellResult"
_MediaCaptureCellResult.__qualname__ = "MediaCaptureCellResult"
MediaCaptureCellResult = _MediaCaptureCellResult


@dataclass(frozen=True)
class _MediaCaptureResult:
    target: str
    matrix_key: str
    cells: tuple[_MediaCaptureCellResult, ...]


_MediaCaptureResult.__name__ = "MediaCaptureResult"
_MediaCaptureResult.__qualname__ = "MediaCaptureResult"
MediaCaptureResult = _MediaCaptureResult


def _png_dimensions(raw_bytes: bytes) -> tuple[int | None, int | None]:
    if len(raw_bytes) < _PNG_HEADER_SIZE:
        return (None, None)
    if raw_bytes[:8] != _PNG_SIGNATURE:
        return (None, None)
    if raw_bytes[12:16] != b"IHDR":
        return (None, None)
    try:
        width = int.from_bytes(raw_bytes[16:20], byteorder="big", signed=False)
        height = int.from_bytes(raw_bytes[20:24], byteorder="big", signed=False)
    except ValueError:
        return (None, None)
    if width <= 0 or height <= 0:
        return (None, None)
    return (width, height)


def _resolve_command(*, design_capture_command: str, target: str) -> tuple[str, tuple[str, ...]]:
    if not isinstance(design_capture_command, str) or not design_capture_command.strip():
        raise MediaCaptureError(
            target=target,
            cell_id="<command>",
            reason="design_capture_command must be a non-empty string",
        )
    if not isinstance(target, str) or not target.strip():
        raise MediaCaptureError(
            target="<unresolved>",
            cell_id="<command>",
            reason="capture target must be a non-empty string",
        )
    try:
        tokens = shlex.split(design_capture_command)
    except ValueError as exc:
        raise MediaCaptureError(
            target=target,
            cell_id="<command>",
            reason=f"design_capture_command is not shell-parseable: {exc}",
        ) from exc
    if not tokens:
        raise MediaCaptureError(
            target=target,
            cell_id="<command>",
            reason="design_capture_command resolved to zero tokens",
        )
    if any(_TARGET_PLACEHOLDER in token for token in tokens):
        tokens = [token.replace(_TARGET_PLACEHOLDER, target) for token in tokens]
    else:
        tokens.append(target)
    if len(tokens) > MAX_CAPTURE_COMMAND_TOKENS:
        raise MediaCaptureError(
            target=target,
            cell_id="<command>",
            reason="design_capture_command declares too many argv tokens",
        )
    return (tokens[0], tuple(tokens[1:]))


def _relative_posix(path: Path, *, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _build_ledger_params(picture: MediaCaptureCellResult, matrix_key: str) -> dict[str, object]:
    cell = picture.cell
    return {
        "cell_id": cell.cell_id,
        "target": cell.target,
        "viewport": cell.viewport.name,
        "viewport_width": cell.viewport.width,
        "viewport_height": cell.viewport.height,
        "theme": cell.theme,
        "state": cell.state,
        "matrix_key": matrix_key,
        "artifact_id": picture.artifact_id,
        "uri": picture.uri,
        "sha256": picture.sha256,
        "size_bytes": picture.size_bytes,
        "width": picture.width,
        "height": picture.height,
        "output_path": picture.output_path,
        "taken_at": picture.taken_at,
    }


def handle_media_capture(
    workspace_root: Path,
    *,
    run_id: str,
    capture_request: CaptureRequest,
    design_capture_command: str,
    output_dir_relpath: str = DEFAULT_OUTPUT_DIR_RELPATH,
    secret: str | None = None,
    executor: _ExecutorLike = run_process,
    per_cell_timeout_seconds: float = DEFAULT_PER_CELL_TIMEOUT_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    trial_picture: bool = False,
    in_steps: CaptureInSteps | None = None,
) -> MediaCaptureResult:
    if not isinstance(workspace_root, Path):
        raise TypeError("workspace_root must be a pathlib.Path")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id must be a non-empty string")
    if not isinstance(capture_request, CaptureRequest):
        raise TypeError("capture_request must be a CaptureRequest")
    if not isinstance(design_capture_command, str) or not design_capture_command.strip():
        raise ValueError("design_capture_command must be a non-empty string")
    if per_cell_timeout_seconds <= 0:
        raise ValueError("per_cell_timeout_seconds must be positive")

    workspace_root = workspace_root.resolve()
    target = capture_request.target
    matrix_key = _matrix_key_for(capture_request)
    try:
        outputs = CaptureOutputFolder(workspace_root, output_dir_relpath)
    except OSError as exc:
        raise MediaCaptureError(
            target=target,
            cell_id=capture_request.matrix[0].cell_id,
            reason=f"the capture folder {output_dir_relpath} cannot be used: {exc}",
            finished=MediaCaptureResult(target=target, matrix_key=matrix_key, cells=()),
        ) from exc
    pictures = dict(in_steps.finished) if in_steps else {}
    cells = capture_request.matrix[: 1 if trial_picture else None]
    failures: list[MediaCaptureError] = []
    for cell in _in_order_of_need(cells, in_steps):
        left = _seconds_left(in_steps, clock(), failed=bool(failures))
        if left <= 0:
            break
        try:
            pictures[cell.cell_id] = _capture_one_cell(
                workspace_root=workspace_root,
                outputs=outputs,
                target=target,
                cell=cell,
                design_capture_command=design_capture_command,
                executor=executor,
                per_cell_timeout_seconds=min(per_cell_timeout_seconds, left),
            )
        except MediaCaptureError as exc:
            cut_off = left < per_cell_timeout_seconds
            if cut_off and _seconds_left(in_steps, clock(), failed=bool(failures)) <= 0:
                break
            failures.append(exc)
            if in_steps is None:
                break
    result = MediaCaptureResult(
        target=target,
        matrix_key=matrix_key,
        cells=tuple(pictures[cell.cell_id] for cell in cells if cell.cell_id in pictures),
    )
    if failures:
        for failure in failures:
            failure.finished = result
        failures[0].failed_later = tuple(failures[1:])
        raise failures[0]

    if len(result.cells) < len(cells):
        return result

    ledger_deadline = min(
        clock() + per_cell_timeout_seconds, in_steps.reply_by if in_steps else math.inf
    )
    try:
        for picture in () if trial_picture else result.cells:
            append_wire_record(
                workspace_root,
                method="tools/call",
                tool_name="media_capture",
                params=_build_ledger_params(picture, matrix_key),
                run_id=run_id,
                secret=secret,
                lock_timeout_s=max(0.0, ledger_deadline - clock()),
            )
    except WireLedgerIOError as exc:
        raise MediaCaptureError(
            target=target,
            cell_id="<ledger>",
            reason=f"the pictures could not be recorded as evidence: {exc}",
            finished=result,
        ) from exc
    return result


def _seconds_left(in_steps: CaptureInSteps | None, now: float, *, failed: bool) -> float:
    if in_steps is None:
        return math.inf
    return (in_steps.reply_by_after_a_failure if failed else in_steps.reply_by) - now


def _in_order_of_need(
    cells: Sequence[CaptureCell], in_steps: CaptureInSteps | None
) -> list[CaptureCell]:
    if in_steps is None:
        return [*cells]
    missing = [cell for cell in cells if cell.cell_id not in in_steps.finished]
    failed = [cell for cell in missing if cell.cell_id in in_steps.failed_before]
    return [*(cell for cell in missing if cell not in failed), *failed]


def register_media_capture_result(
    manifest: MediaManifest,
    *,
    workspace: Workspace,
    result: MediaCaptureResult,
    before_set: bool = False,
    missing: Sequence[CaptureCell] = (),
    project: str = "",
    from_earlier_calls: frozenset[str] = frozenset(),
) -> None:
    capture_call = new_artifact_id()
    pictures = [_captured_bytes(workspace, result.target, cell) for cell in result.cells]
    rows: list[dict[str, str]] = []
    for cell, picture in zip(result.cells, pictures, strict=True):
        title = Path(cell.output_path).name
        identity_key = capture_identity(cell.artifact_id)
        cache_path = write_durable_media_cache(workspace, cell.artifact_id, picture)
        manifest.add(
            title=title,
            mime_type="image/png",
            modality="image",
            raw_bytes=picture,
            extras=MediaEntryExtras(
                artifact_id=cell.artifact_id,
                identity_key=identity_key,
                source_path=cell.output_path,
                cache_path=cache_path,
                byte_loader=_workspace_artifact_loader(workspace, cache_path, "")
                if cache_path
                else None,
            ),
        )
        rows.append(
            {
                "artifact_id": cell.artifact_id,
                "uri": cell.uri,
                "mime_type": "image/png",
                "title": title,
                "modality": "image",
                "source_path": "",
                "cache_path": cache_path,
                "identity_key": identity_key,
                "kept_for": BEFORE_SET if before_set else "",
                "missing_pictures": _picture_names(missing),
                "target": result.target,
                "picture": _picture_names([cell.cell]),
                "capture_call": capture_call,
                "project": project,
                "from_an_earlier_call": cell.taken_at if cell.uri in from_earlier_calls else "",
            }
        )
    persist_media_registry_rows(workspace, rows)


def _captured_bytes(workspace: Workspace, target: str, cell: MediaCaptureCellResult) -> bytes:
    try:
        picture = DEFAULT_FILE_BACKEND.read_bytes(Path(workspace.absolute_path(cell.output_path)))
    except OSError as exc:
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell.cell_id,
            reason=f"the captured picture {cell.output_path} cannot be read: {exc}",
        ) from exc
    if hashlib.sha256(picture).hexdigest() != cell.sha256:
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell.cell_id,
            reason=f"another capture replaced {cell.output_path} meanwhile; capture again",
        )
    return picture


def handle_media_capture_tool(
    session: CoordinationSessionLike,
    workspace: Workspace,
    params: dict[str, object],
    *,
    clock: Callable[[], float] = time.monotonic,
) -> object:
    from ralph.mcp.tools.coordination import (
        InvalidParamsError,
        ToolContent,
        ToolResult,
        require_capability,
    )
    from ralph.mcp.tools.workspace._media_session import _get_media_manifest
    from ralph.mcp.tools.workspace._utils import MEDIA_CAPTURE_CAPABILITY
    from ralph.project_policy.capture_failure_record import settle_agents_pictures

    require_capability(session, MEDIA_CAPTURE_CAPABILITY, "Media capture")
    target = params.get("target")
    if not isinstance(target, str) or not target.strip():
        raise InvalidParamsError("media_capture requires a non-empty target")
    if session.broker_secret is None:
        raise InvalidParamsError(
            "media_capture requires a broker secret so every capture is wire-ledger-backed"
        )
    workspace_root = Path(workspace.absolute_path(""))
    try:
        policy_markdown = workspace.read(_CAPTURE_POLICY_RELPATH)
        facts = parse_policy_facts(policy_markdown, target=target)
    except (OSError, ValueError) as exc:
        raise InvalidParamsError(
            "media_capture requires a resolved design-system policy with declared "
            f"renderer and matrix facts: {exc}"
        ) from exc
    command = facts.design_capture_command
    is_declared_page = declared_capture(policy_markdown) == (command, facts.target)
    request = CaptureRequest.build(
        target=facts.target,
        viewports=facts.viewports,
        themes=facts.themes,
        states=facts.states,
    )
    manifest = _get_media_manifest(session)
    if manifest is None:
        raise InvalidParamsError(
            "media_capture requires an active session manifest for replayable captures"
        )
    started = clock()
    state = project_state(workspace_root, policy_markdown, facts.target)
    project = pictured_project(workspace_root)
    earlier = _still_valid(manifest.unfinished_capture(facts.target), state, workspace)
    incomplete: dict[str, object] = {}
    failures: tuple[MediaCaptureError, ...] = ()
    try:
        result = handle_media_capture(
            workspace_root,
            run_id=session.run_id,
            capture_request=request,
            design_capture_command=command,
            secret=session.broker_secret,
            clock=clock,
            in_steps=CaptureInSteps(
                finished={picture.cell.cell_id: picture for picture in earlier.finished},
                failed_before=earlier.failed,
                reply_by=started + reply_budget_seconds(),
                reply_by_after_a_failure=started
                + min(reply_budget_seconds(), _SECONDS_WITH_A_FAILURE),
            ),
        )
    except MediaCaptureError as exc:
        if exc.finished is None or all(cell.cell_id != exc.cell_id for cell in request.matrix):
            raise
        result = exc.finished
        failures = (exc, *exc.failed_later)
    taken = {picture.cell.cell_id for picture in result.cells}
    missing = tuple(cell for cell in request.matrix if cell.cell_id not in taken)
    errors = {failure.cell_id: failure.reason for failure in failures}
    if missing:
        unchanged = state is not None and state == project_state(
            workspace_root, policy_markdown, facts.target
        )
        manifest.keep_unfinished_capture(
            facts.target,
            UnfinishedCapture(state, result.cells, earlier.failed.union(errors))
            if state is not None and unchanged
            else None,
        )
        incomplete = _incomplete_set(missing, errors, len(request.matrix))
        incomplete["next_step"] = _next_step(
            [cell for cell in missing if cell.cell_id in errors],
            manifest.count_failed_capture(facts.target),
            more_to_take=len(taken) > len(earlier.finished)
            and any(cell.cell_id not in earlier.failed for cell in missing),
            only_missing=unchanged,
        )
    else:
        manifest.forget_failed_captures(facts.target)
    reused = frozenset(picture.uri for picture in earlier.finished)
    register_media_capture_result(
        manifest,
        workspace=workspace,
        result=result,
        missing=missing,
        project=project if project == pictured_project(workspace_root) else "",
        from_earlier_calls=reused,
    )
    if is_declared_page:
        settle_agents_pictures(
            workspace_root,
            command,
            request,
            [picture.cell for picture in result.cells],
            errors,
            some_are_new=any(picture.uri not in reused for picture in result.cells),
        )
    payload: dict[str, object] = {
        **incomplete,
        **({"older_pictures": _older_pictures(len(reused), len(taken))} if reused else {}),
        "target": result.target,
        "matrix_key": result.matrix_key,
        "captures": [
            _capture_row(picture, named=bool(incomplete), reused=picture.uri in reused)
            for picture in result.cells
        ],
    }
    return ToolResult(
        content=[ToolContent.text_content(json.dumps(payload, separators=(",", ":")))],
        is_error=bool(incomplete),
    )


def _still_valid(earlier: object, state: str | None, workspace: Workspace) -> UnfinishedCapture:
    nothing = UnfinishedCapture("", (), frozenset())
    if not isinstance(earlier, UnfinishedCapture) or state != earlier.state:
        return nothing
    try:
        for picture in earlier.finished:
            _captured_bytes(workspace, picture.cell.target, picture)
    except MediaCaptureError:
        return nothing
    return earlier


def _picture(cell: CaptureCell) -> dict[str, object]:
    return {
        "viewport": f"{cell.viewport.width}x{cell.viewport.height}",
        "theme": cell.theme,
        "state": cell.state,
    }


def _picture_names(cells: Sequence[CaptureCell]) -> str:
    names = [
        f"{cell.viewport.width}x{cell.viewport.height} {cell.theme} {cell.state}"
        for cell in cells[:_NAMED_PICTURES]
    ]
    rest = len(cells) - len(names)
    return ", ".join([*names, *([f"and {rest} more"] if rest else [])])


def _capture_row(cell: MediaCaptureCellResult, *, named: bool, reused: bool) -> dict[str, object]:
    return {
        "cell_id": cell.cell.cell_id,
        "uri": cell.uri,
        "sha256": cell.sha256,
        "width": cell.width,
        "height": cell.height,
        **(_picture(cell.cell) if named else {}),
        **({"from_an_earlier_call": cell.taken_at} if reused else {}),
    }


def _older_pictures(older: int, finished: int) -> str:
    return name_tools_for_connected_client(
        f"{older} of {finished} pictures are from an earlier call. If you rebuilt or restarted the "
        "app since then, they may show the old version. Once the set is complete, another "
        "media_capture call takes all of them again."
    )


def _incomplete_set(
    missing: Sequence[CaptureCell], errors: Mapping[str, str], total: int
) -> dict[str, object]:
    failed = [
        {"target": cell.target, **_picture(cell), "error": errors[cell.cell_id]}
        for cell in missing
        if cell.cell_id in errors
    ]
    not_attempted = [cell for cell in missing if cell.cell_id not in errors]
    return {
        "incomplete_set": (
            f"{total - len(missing)} of {total} pictures, {len(failed)} failed, "
            f"{len(not_attempted)} not attempted"
        ),
        **({"failed_picture": failed[0]} if failed else {}),
        **({"other_failed_pictures": failed[1:]} if failed[1:] else {}),
        **({"not_attempted": _picture_names(not_attempted)} if not_attempted else {}),
    }


def _next_step(
    failed: Sequence[CaptureCell],
    incomplete_in_a_row: int,
    *,
    more_to_take: bool,
    only_missing: bool,
) -> str:
    takes = (
        "it takes only the missing pictures if no project file changes before that, and "
        "otherwise the whole set. The finished pictures then stay as they are, even if you "
        "rebuild or restart the app"
        if only_missing
        else "it captures the whole set again"
    )
    incomplete = f"This set was incomplete {incomplete_in_a_row} times in a row"
    repeat = (
        f"{'' if failed else 'The time for one call is used up. '}"
        f"Call media_capture once more with the same target; {takes}. If that fails too, go on"
        if incomplete_in_a_row == 1 or (only_missing and more_to_take)
        else f"{incomplete}, and this time these pictures failed: "
        f"{_picture_names(failed)}. Do not call media_capture again unless you have changed "
        "what caused the error. Go on"
        if failed
        else f"{incomplete}, and this time the time for one call was used up. The next call would "
        "begin again, because git could not confirm that no project file had changed. Do not call "
        "media_capture again while that is so. Go on"
    )
    return name_tools_for_connected_client(
        f"{repeat} with the pictures under `captures` and name the missing ones in your result. "
        "This set is not complete evidence: a design_verdict on it may report findings, but it "
        "must not pass."
    )


def _matrix_key_for(capture_request: CaptureRequest) -> str:
    from ralph.visual.capture_lifecycle import compute_matrix_key

    return compute_matrix_key(
        viewports=capture_request.viewports,
        themes=capture_request.themes,
        states=capture_request.states,
    )


def _capture_one_cell(
    *,
    workspace_root: Path,
    outputs: CaptureOutputFolder,
    target: str,
    cell: CaptureCell,
    design_capture_command: str,
    executor: _ExecutorLike,
    per_cell_timeout_seconds: float,
) -> MediaCaptureCellResult:
    try:
        cell_output_abs = outputs.free_path(cell.cell_id)
    except OSError as exc:
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=f"no output path for the picture: {exc}",
        ) from exc

    env = _build_cell_env(
        target=target,
        cell=cell,
        cell_output_abs=cell_output_abs,
    )
    command, args = _resolve_command(
        design_capture_command=design_capture_command,
        target=target,
    )
    options = ProcessRunOptions(
        cwd=str(workspace_root),
        env=env,
        timeout=per_cell_timeout_seconds,
        capture_output=True,
        label=f"media-capture:{cell.cell_id}",
    )

    try:
        result = executor(command, args, options=options)
    except Exception as exc:
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=f"renderer invocation raised: {exc}",
        ) from exc

    if not isinstance(result, ProcessResult):
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=(f"executor returned {type(result).__name__}; expected ProcessResult"),
        )
    if not result.succeeded:
        limit = (
            f", which means a time limit; Ralph Workflow allows {per_cell_timeout_seconds:g} s "
            "per picture"
            if result.returncode == TIMEOUT_EXIT_CODE
            else ""
        )
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=(
                f"renderer exited with returncode={result.returncode}{limit}: "
                f"{result.stderr.strip() or result.stdout.strip() or '<no output>'}"
            ),
            returncode=result.returncode,
        )

    try:
        return _finalize_cell(
            workspace_root=workspace_root,
            target=target,
            cell=cell,
            cell_output_abs=cell_output_abs,
        )
    except MediaCaptureError as exc:
        exc.returncode = result.returncode
        raise


def _build_cell_env(
    *,
    target: str,
    cell: CaptureCell,
    cell_output_abs: Path,
) -> dict[str, str]:
    return {
        _CAPTURE_OUTPUT_ENV: str(cell_output_abs),
        _CAPTURE_TARGET_ENV: target,
        _CAPTURE_VIEWPORT_ENV: cell.viewport.name,
        _CAPTURE_VIEWPORT_WIDTH_ENV: str(cell.viewport.width),
        _CAPTURE_VIEWPORT_HEIGHT_ENV: str(cell.viewport.height),
        _CAPTURE_THEME_ENV: cell.theme,
        _CAPTURE_STATE_ENV: cell.state,
        _CAPTURE_CELL_ID_ENV: cell.cell_id,
    }


def _finalize_cell(
    *,
    workspace_root: Path,
    target: str,
    cell: CaptureCell,
    cell_output_abs: Path,
) -> MediaCaptureCellResult:
    if not cell_output_abs.exists():
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=(f"renderer succeeded but did not write {cell_output_abs}"),
        )
    try:
        real_output = cell_output_abs.resolve(strict=True)
    except OSError as exc:
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=f"failed to resolve {cell_output_abs}: {exc}",
        ) from exc
    if not real_output.is_relative_to(workspace_root):
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=(f"resolved cell output {real_output} is outside workspace root"),
        )

    try:
        raw_bytes = real_output.read_bytes()
    except OSError as exc:
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=(
                f"the output {real_output} cannot be read: {exc.strerror}. The capture command "
                "must write one PNG file to the path in RALPH_CAPTURE_OUTPUT"
            ),
        ) from exc
    if not raw_bytes:
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=f"renderer wrote an empty file at {real_output}",
        )
    if raw_bytes[:8] != _PNG_SIGNATURE:
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=(f"cell output {real_output} is not a PNG (missing signature)"),
        )

    width, height = _png_dimensions(raw_bytes)
    if width is None or height is None:
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=(f"cell output {real_output} PNG IHDR is malformed or missing"),
        )

    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    size_bytes = len(raw_bytes)
    artifact_id = new_artifact_id()
    uri = build_media_uri(artifact_id)
    relpath = _relative_posix(real_output, root=workspace_root)

    return MediaCaptureCellResult(
        cell=cell,
        artifact_id=artifact_id,
        uri=uri,
        sha256=sha256,
        size_bytes=size_bytes,
        width=width,
        height=height,
        output_path=relpath,
        taken_at=datetime.now().astimezone().isoformat(timespec="seconds"),
    )


__all__ = [
    "DEFAULT_OUTPUT_DIR_RELPATH",
    "DEFAULT_PER_CELL_TIMEOUT_SECONDS",
    "CaptureInSteps",
    "MediaCaptureCellResult",
    "MediaCaptureError",
    "MediaCaptureResult",
    "handle_media_capture",
    "handle_media_capture_tool",
    "register_media_capture_result",
]
