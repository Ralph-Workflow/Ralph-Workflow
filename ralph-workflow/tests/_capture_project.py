from __future__ import annotations

import json
import struct
from typing import TYPE_CHECKING

from ralph.mcp.tools.workspace import handle_media_capture_tool
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH
from ralph.workspace import FsWorkspace
from tests.mock_session_with_manifest import MockSessionWithManifest

if TYPE_CHECKING:
    from pathlib import Path

PNG = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 375, 812) + b"0" * 9
CAPTURES = ".agent/tmp/visual-captures"
WRITES_A_FOLDER = 'mkdir "$RALPH_CAPTURE_OUTPUT"\necho x > "$RALPH_CAPTURE_OUTPUT/page.png"\n'
WRITES_A_PICTURE = 'cat page.png > "$RALPH_CAPTURE_OUTPUT"\n'


def project_whose_capture_writes_a_folder(tmp_path: Path) -> FsWorkspace:
    workspace = FsWorkspace(tmp_path)
    workspace.write(
        DESIGN_SYSTEM_POLICY_RELPATH,
        "# Design system\n\n"
        "RALPH-FACT: design_capture_command: sh capture.sh\n"
        "RALPH-FACT: design_target: /shop\n"
        "RALPH-FACT: viewports: 375x812, 1440x900\n"
        "RALPH-FACT: themes: light\n"
        "RALPH-FACT: states: default, empty, loading, error, overflow\n",
    )
    (tmp_path / "page.png").write_bytes(PNG)
    workspace.write("capture.sh", WRITES_A_FOLDER)
    return workspace


def first_output(workspace: FsWorkspace) -> Path:
    take_pictures(workspace)
    return min((workspace.root / CAPTURES).iterdir())


def files_in(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


def take_pictures(workspace: FsWorkspace) -> tuple[bool, dict[str, object]]:
    session = MockSessionWithManifest("media.capture", broker_secret="secret")
    result = handle_media_capture_tool(session, workspace, {"target": "/shop"})
    return result.is_error, json.loads(result.content[0].text)


def assert_left_and_named_anew(workspace: FsWorkspace, folder: Path) -> None:
    before = files_in(folder)
    workspace.write("capture.sh", WRITES_A_PICTURE)

    is_error, reply = take_pictures(workspace)
    again, _ = take_pictures(workspace)

    assert not is_error and not again
    assert len(reply["captures"]) == 10
    assert files_in(folder) == before
    assert folder.with_name(f"{folder.stem}-2.png").read_bytes() == PNG
    assert not folder.with_name(f"{folder.stem}-3.png").exists()
