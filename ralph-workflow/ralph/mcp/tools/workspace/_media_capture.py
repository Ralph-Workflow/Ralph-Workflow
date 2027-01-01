from __future__ import annotations

import hashlib
import json
import shlex
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ralph.executor._process_result import ProcessResult
from ralph.executor._process_run_options import ProcessRunOptions
from ralph.executor.process import run_process
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.multimodal._media_entry_extras import MediaEntryExtras
from ralph.mcp.multimodal._resource_link import capture_identity
from ralph.mcp.multimodal.resources import (
    MediaManifest,
    build_media_uri,
    new_artifact_id,
)
from ralph.mcp.server._wire_ledger import WireLedgerIOError, append_wire_record
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client
from ralph.mcp.tools.workspace._capture_output import CaptureOutputFolder
from ralph.mcp.tools.workspace._media_io import (
    BEFORE_SET,
    persist_media_registry_rows,
    write_durable_media_cache,
)
from ralph.mcp.tools.workspace._media_session import _workspace_artifact_loader
from ralph.visual.capture_request import CaptureRequest
from ralph.visual.policy_facts import MAX_CAPTURE_COMMAND_TOKENS, parse_policy_facts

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
    __slots__ = ("cell_id", "finished", "reason", "returncode", "target")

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


def _build_ledger_params(
    *,
    cell: CaptureCell,
    artifact_id: str,
    uri: str,
    sha256: str,
    size_bytes: int,
    width: int | None,
    height: int | None,
    output_path: str,
    matrix_key: str,
) -> dict[str, object]:
    return {
        "cell_id": cell.cell_id,
        "target": cell.target,
        "viewport": cell.viewport.name,
        "viewport_width": cell.viewport.width,
        "viewport_height": cell.viewport.height,
        "theme": cell.theme,
        "state": cell.state,
        "matrix_key": matrix_key,
        "artifact_id": artifact_id,
        "uri": uri,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "width": width,
        "height": height,
        "output_path": output_path,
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
    results: list[_MediaCaptureCellResult] = []
    pending_ledger: list[dict[str, object]] = []

    for cell in capture_request.matrix[: 1 if trial_picture else None]:
        try:
            cell_result, ledger_params = _capture_one_cell(
                workspace_root=workspace_root,
                outputs=outputs,
                target=target,
                cell=cell,
                matrix_key=matrix_key,
                design_capture_command=design_capture_command,
                executor=executor,
                per_cell_timeout_seconds=per_cell_timeout_seconds,
            )
        except MediaCaptureError as exc:
            exc.finished = MediaCaptureResult(
                target=target, matrix_key=matrix_key, cells=tuple(results)
            )
            raise
        results.append(cell_result)
        pending_ledger.append(ledger_params)

    captured = MediaCaptureResult(target=target, matrix_key=matrix_key, cells=tuple(results))
    ledger_deadline = clock() + per_cell_timeout_seconds
    try:
        for params in () if trial_picture else pending_ledger:
            append_wire_record(
                workspace_root,
                method="tools/call",
                tool_name="media_capture",
                params=params,
                run_id=run_id,
                secret=secret,
                lock_timeout_s=max(0.0, ledger_deadline - clock()),
            )
    except WireLedgerIOError as exc:
        raise MediaCaptureError(
            target=target,
            cell_id="<ledger>",
            reason=f"the pictures could not be recorded as evidence: {exc}",
            finished=captured,
        ) from exc
    return captured


def register_media_capture_result(
    manifest: MediaManifest,
    *,
    workspace: Workspace,
    result: MediaCaptureResult,
    before_set: bool = False,
    missing: Sequence[CaptureCell] = (),
) -> None:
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
) -> object:
    from ralph.mcp.tools.coordination import (
        InvalidParamsError,
        ToolContent,
        ToolResult,
        require_capability,
    )
    from ralph.mcp.tools.workspace._media_session import _get_media_manifest
    from ralph.mcp.tools.workspace._utils import MEDIA_CAPTURE_CAPABILITY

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
    incomplete: dict[str, object] = {}
    missing: tuple[CaptureCell, ...] = ()
    try:
        result = handle_media_capture(
            workspace_root,
            run_id=session.run_id,
            capture_request=request,
            design_capture_command=facts.design_capture_command,
            secret=session.broker_secret,
        )
    except MediaCaptureError as exc:
        failed = next((cell for cell in request.matrix if cell.cell_id == exc.cell_id), None)
        if failed is None or exc.finished is None:
            raise
        result = exc.finished
        missing = tuple(request.matrix[len(result.cells) :])
        incomplete = _incomplete_set(failed, exc.reason, len(result.cells), len(request.matrix))
        incomplete["next_step"] = _next_step(failed, manifest.count_failed_capture(facts.target))
    else:
        manifest.forget_failed_captures(facts.target)
    register_media_capture_result(manifest, workspace=workspace, result=result, missing=missing)
    payload: dict[str, object] = {
        **incomplete,
        "target": result.target,
        "matrix_key": result.matrix_key,
        "captures": [_capture_row(cell, named=bool(incomplete)) for cell in result.cells],
    }
    return ToolResult(
        content=[ToolContent.text_content(json.dumps(payload, separators=(",", ":")))],
        is_error=bool(incomplete),
    )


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


def _capture_row(cell: MediaCaptureCellResult, *, named: bool) -> dict[str, object]:
    return {
        "cell_id": cell.cell.cell_id,
        "uri": cell.uri,
        "sha256": cell.sha256,
        "width": cell.width,
        "height": cell.height,
        **(_picture(cell.cell) if named else {}),
    }


def _incomplete_set(
    failed: CaptureCell, reason: str, finished: int, total: int
) -> dict[str, object]:
    return {
        "incomplete_set": (
            f"{finished} of {total} pictures, 1 failed, {total - finished - 1} not attempted"
        ),
        "failed_picture": {"target": failed.target, **_picture(failed), "error": reason},
    }


def _next_step(failed: CaptureCell, failures_in_a_row: int) -> str:
    repeat = (
        "Call media_capture once more with the same target; it captures the whole set again. "
        "If that fails too, go on"
        if failures_in_a_row == 1
        else f"This target has failed {failures_in_a_row} times in a row, this time at "
        f"{_picture_names([failed])}. Do not call media_capture again unless you have changed "
        "what caused the error. Go on"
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
    matrix_key: str,
    design_capture_command: str,
    executor: _ExecutorLike,
    per_cell_timeout_seconds: float,
) -> tuple[_MediaCaptureCellResult, dict[str, object]]:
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
        raise MediaCaptureError(
            target=target,
            cell_id=cell.cell_id,
            reason=(
                f"renderer exited with returncode={result.returncode}: "
                f"{result.stderr.strip() or result.stdout.strip() or '<no output>'}"
            ),
            returncode=result.returncode,
        )

    try:
        return _finalize_cell(
            workspace_root=workspace_root,
            target=target,
            cell=cell,
            matrix_key=matrix_key,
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
    matrix_key: str,
    cell_output_abs: Path,
) -> tuple[_MediaCaptureCellResult, dict[str, object]]:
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

    params = _build_ledger_params(
        cell=cell,
        artifact_id=artifact_id,
        uri=uri,
        sha256=sha256,
        size_bytes=size_bytes,
        width=width,
        height=height,
        output_path=relpath,
        matrix_key=matrix_key,
    )
    result = MediaCaptureCellResult(
        cell=cell,
        artifact_id=artifact_id,
        uri=uri,
        sha256=sha256,
        size_bytes=size_bytes,
        width=width,
        height=height,
        output_path=relpath,
    )
    return (result, params)


__all__ = [
    "DEFAULT_OUTPUT_DIR_RELPATH",
    "DEFAULT_PER_CELL_TIMEOUT_SECONDS",
    "MediaCaptureCellResult",
    "MediaCaptureError",
    "MediaCaptureResult",
    "handle_media_capture",
    "handle_media_capture_tool",
    "register_media_capture_result",
]
