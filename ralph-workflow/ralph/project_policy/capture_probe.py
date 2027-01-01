from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Final

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.tools.workspace import _media_capture
from ralph.project_policy.capture_failure_record import (
    capture_failure_cause,
    capture_failure_is_unproven,
    capture_failure_stands,
    report_capture_failure,
    settle_captured_pictures,
)
from ralph.visual.capture_request import CaptureRequest
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH, parse_policy_facts

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.workspace.protocol import Workspace

_PROBE_FOLDER: Final[str] = ".agent/tmp"


def _remove_probe_picture(folder: Path, cell_id: str) -> None:
    for path in DEFAULT_FILE_BACKEND.glob(folder, f"{cell_id}*.png"):
        with suppress(OSError):
            DEFAULT_FILE_BACKEND.unlink(path)


def _say_nothing(_message: str) -> None:
    return None


def probe_rejected_capture(
    workspace: Workspace, announce: Callable[[str], None] = _say_nothing
) -> str:
    if not capture_failure_is_unproven(workspace):
        return ""
    workspace_root = Path(workspace.absolute_path(""))
    try:
        facts = parse_policy_facts(workspace.read(DESIGN_SYSTEM_POLICY_RELPATH))
        request = CaptureRequest.build(
            target=facts.target,
            viewports=facts.viewports,
            themes=facts.themes,
            states=facts.states,
        )
    except (OSError, ValueError) as exc:
        return f"the capture command could not be tried ({exc}); the recorded failure stands"
    command = facts.design_capture_command
    announce(
        "project-policy-readiness: trying the capture command with one picture, because its last "
        "failure is recorded and it is not known to have worked since"
    )
    try:
        result = _media_capture.handle_media_capture(
            workspace_root,
            run_id="policy-capture-probe",
            capture_request=request,
            design_capture_command=command,
            output_dir_relpath=_PROBE_FOLDER,
            trial_picture=True,
        )
    except _media_capture.MediaCaptureError as exc:
        cause = capture_failure_cause(exc.reason)
        if exc.returncode is None and capture_failure_stands(workspace, command, request):
            return f"the capture command could not be tried ({cause}); the recorded failure stands"
        report_capture_failure(workspace_root, command, exc.reason, cell=request.matrix[0])
        return f"the capture command failed when tried with one picture: {cause}"
    finally:
        _remove_probe_picture(workspace_root / _PROBE_FOLDER, request.matrix[0].cell_id)
    settle_captured_pictures(workspace_root, command, request, [done.cell for done in result.cells])
    return "the capture command took a picture, so its recorded failure is no policy finding"


__all__ = ["probe_rejected_capture"]
