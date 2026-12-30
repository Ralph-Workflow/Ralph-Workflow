from __future__ import annotations

import json
from typing import TYPE_CHECKING
from uuid import UUID

import pytest

from ralph.mcp.multimodal.capabilities import MultimodalModelIdentity
from ralph.mcp.multimodal.resources import MediaManifest
from ralph.mcp.tools.workspace import MEDIA_READ_CAPABILITY, handle_read_media
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

_BOUND = 256


class _NewSession:
    session_id = "session"
    run_id = "run"
    drain = "development"

    def __init__(self) -> None:
        self.media_manifest = MediaManifest()
        self.model_identity = MultimodalModelIdentity(provider="claude", model_id="claude")

    def check_capability(self, capability: str) -> object:
        return capability == MEDIA_READ_CAPABILITY


@pytest.fixture
def workspace(tmp_path: Path) -> FsWorkspace:
    (tmp_path / "doc.pdf").write_bytes(b"%PDF-1.4")
    return FsWorkspace(tmp_path)


def _row(artifact_id: str) -> dict[str, str]:
    return {
        "artifact_id": artifact_id,
        "uri": f"ralph://media/{artifact_id}",
        "mime_type": "application/pdf",
        "title": "doc.pdf",
        "modality": "pdf",
        "source_path": "doc.pdf",
        "cache_path": ".agent/tmp/media/evicted",
    }


def _registry(workspace: FsWorkspace) -> Path:
    path = workspace.root / ".agent" / "tmp" / "media_registry.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _rows(workspace: FsWorkspace) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = json.loads(_registry(workspace).read_text())["artifacts"]
    return rows


def test_the_first_read_of_a_new_process_cuts_a_registry_that_grew(workspace: FsWorkspace) -> None:
    old = [_row(str(UUID(int=number))) for number in range(600)]
    _registry(workspace).write_text(json.dumps({"schema_version": "2", "artifacts": old}))

    handle_read_media(_NewSession(), workspace, {"path": "doc.pdf"})

    rows = _rows(workspace)
    assert len(rows) == _BOUND
    assert rows[:-1] == old[-(_BOUND - 1) :]
    assert rows[-1]["artifact_id"] not in {row["artifact_id"] for row in old}


def test_a_handle_has_one_row(workspace: FsWorkspace) -> None:
    session = _NewSession()
    for _ in range(3):
        handle_read_media(session, workspace, {"path": "doc.pdf"})

    assert len(_rows(workspace)) == 1


def test_an_older_handle_still_opens_from_its_source(workspace: FsWorkspace) -> None:
    kept = _row(str(UUID(int=1)))
    _registry(workspace).write_text(json.dumps({"schema_version": "2", "artifacts": [kept]}))
    handle_read_media(_NewSession(), workspace, {"path": "doc.pdf"})

    replay = handle_read_media(_NewSession(), workspace, {"path": kept["uri"]})

    assert replay.is_error is False


def test_a_source_replaced_by_a_link_to_outside_is_not_served(workspace: FsWorkspace) -> None:
    kept = _row(str(UUID(int=1)))
    _registry(workspace).write_text(json.dumps({"schema_version": "2", "artifacts": [kept]}))
    outside = workspace.root.parent / "outside.pdf"
    outside.write_bytes(b"%PDF-secret")
    source = workspace.root / "doc.pdf"
    source.unlink()
    source.symlink_to(outside)

    replay = handle_read_media(_NewSession(), workspace, {"path": kept["uri"]})

    assert replay.is_error is True
    assert "doc.pdf" in str(replay.content[0])
