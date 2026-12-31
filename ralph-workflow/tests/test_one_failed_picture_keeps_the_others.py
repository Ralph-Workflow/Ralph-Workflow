from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.server import wire_evidence_for
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_ENV
from ralph.mcp.tools.workspace import handle_media_capture_tool, handle_read_media
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH
from ralph.workspace import FsWorkspace
from tests.mock_session_with_manifest import MockSessionWithManifest

if TYPE_CHECKING:
    from pathlib import Path

_SECRET = "secret"
_FAILS_AT = 'if [ "$RALPH_CAPTURE_VIEWPORT_WIDTH $RALPH_CAPTURE_STATE" = "%s" ]; then\n'
_CAPTURE = 'echo x >> taken\ncat page.png > "$RALPH_CAPTURE_OUTPUT"\n'
_SIZE = (375).to_bytes(4, "big") + (812).to_bytes(4, "big")


@pytest.fixture
def workspace(tmp_path: Path) -> FsWorkspace:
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
    (tmp_path / "page.png").write_bytes(
        b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0d" + b"IHDR" + _SIZE + b"0" * 9
    )
    workspace.write("capture.sh", _CAPTURE)
    return workspace


def _capture(workspace: FsWorkspace) -> tuple[bool, dict[str, object]]:
    session = MockSessionWithManifest("media.capture", broker_secret=_SECRET)
    result = handle_media_capture_tool(session, workspace, {"target": "/shop"})
    return result.is_error, json.loads(result.content[0].text)


def _fail_at(workspace: FsWorkspace, picture: str, how: str) -> None:
    workspace.write("capture.sh", _FAILS_AT % picture + f"  {how}\nfi\n{_CAPTURE}")


@pytest.mark.parametrize(
    ("how", "error"),
    [("echo browser died >&2; exit 1", "browser died"), ("exit 0", "did not write")],
)
def test_the_reply_names_the_failed_picture_and_the_next_step(
    workspace: FsWorkspace, how: str, error: str
) -> None:
    _fail_at(workspace, "1440 loading", how)

    is_error, reply = _capture(workspace)

    assert is_error
    assert reply["incomplete_set"] == "7 of 10 pictures, 1 failed, 2 not attempted"
    failed = reply["failed_picture"]
    assert error in failed.pop("error")
    assert failed == {
        "target": "/shop",
        "viewport": "1440x900",
        "theme": "light",
        "state": "loading",
    }
    assert "Call media_capture once more" in reply["next_step"]
    assert "must not pass" in reply["next_step"]
    assert len((workspace.root / "taken").read_text().splitlines()) == 7


def test_the_finished_pictures_can_be_opened_but_are_no_evidence(workspace: FsWorkspace) -> None:
    _fail_at(workspace, "1440 loading", "exit 1")

    _, reply = _capture(workspace)

    captures = reply["captures"]
    assert [(row["viewport"], row["state"]) for row in captures[-2:]] == [
        ("1440x900", "default"),
        ("1440x900", "empty"),
    ]
    for row in captures:
        opened = handle_read_media(
            MockSessionWithManifest("media.read"), workspace, {"path": row["uri"]}
        )
        assert not opened.is_error
    assert not wire_evidence_for(
        workspace.root, "test-run", tool_name="media_capture", secret=_SECRET
    )


def test_the_next_step_names_the_tool_as_the_client_does(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, "mcp__ralph__")
    _fail_at(workspace, "1440 loading", "exit 1")

    _, reply = _capture(workspace)

    assert "Call mcp__ralph__media_capture once more" in reply["next_step"]


def test_a_failure_of_the_first_picture_is_explained_too(workspace: FsWorkspace) -> None:
    _fail_at(workspace, "375 default", "exit 1")

    is_error, reply = _capture(workspace)

    assert is_error
    assert reply["incomplete_set"] == "0 of 10 pictures, 1 failed, 9 not attempted"
    assert reply["captures"] == []


def test_a_complete_set_is_reported_as_before(workspace: FsWorkspace) -> None:
    is_error, reply = _capture(workspace)

    assert not is_error
    assert set(reply) == {"target", "matrix_key", "captures"}
    assert len(reply["captures"]) == 10
    assert set(reply["captures"][0]) == {"cell_id", "uri", "sha256", "width", "height"}
    assert wire_evidence_for(workspace.root, "test-run", tool_name="media_capture", secret=_SECRET)
