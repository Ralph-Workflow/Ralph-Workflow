from __future__ import annotations

import base64
import contextlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

import pytest

from ralph.executor import ProcessResult
from ralph.mcp.artifacts.file_backend import PathFileBackend
from ralph.mcp.multimodal.capabilities import MultimodalModelIdentity
from ralph.mcp.multimodal.resources import MediaManifest
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.runtime import (
    JsonRpcRequest,
    McpServer,
    ServerState,
    build_ralph_tool_registry,
)
from ralph.mcp.tools.coordination import ImageContent
from ralph.mcp.tools.workspace import (
    MediaCaptureError,
    handle_media_capture,
    handle_read_media,
    register_media_capture_result,
)
from ralph.visual.capture_request import CaptureRequest
from ralph.visual.policy_facts import Viewport
from ralph.workspace.fs import FsWorkspace
from tests.mock_session_with_manifest import MockSessionWithManifest

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ralph.executor import ProcessRunOptions
    from ralph.mcp.server.runtime import JsonRpcResponse
    from ralph.mcp.tools.coordination import ToolResult
    from ralph.mcp.tools.workspace import MediaCaptureResult

_BOUND = 256
_BEFORE = b"before"
_AFTER = b"after"


def _png(marker: bytes) -> bytes:
    size = (320).to_bytes(4, "big") + (180).to_bytes(4, "big")
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0d" + b"IHDR" + size + marker


def _claude() -> MockSessionWithManifest:
    return MockSessionWithManifest(
        "media.read", model_identity=MultimodalModelIdentity(provider="claude", model_id="claude")
    )


def _codex() -> MockSessionWithManifest:
    return MockSessionWithManifest(
        "media.read",
        model_identity=MultimodalModelIdentity(
            provider="openai", model_id="gpt-6.2-sol", transport="codex"
        ),
        codex_client_version="0.152.0",
    )


NewSession = pytest.mark.parametrize("new_session", [_claude, _codex])


@pytest.fixture
def workspace(tmp_path: Path) -> FsWorkspace:
    return FsWorkspace(tmp_path)


def _take(workspace: FsWorkspace, marker: bytes) -> MediaCaptureResult:
    def render(
        command: str, args: Sequence[str] = (), *, options: ProcessRunOptions | None = None
    ) -> ProcessResult:
        assert options is not None and options.env is not None
        Path(options.env["RALPH_CAPTURE_OUTPUT"]).write_bytes(_png(marker))
        return ProcessResult((command, *args), 0, "", "")

    return handle_media_capture(
        workspace.root,
        run_id="run",
        capture_request=CaptureRequest.build(
            target="page",
            viewports=(Viewport("narrow", 375, 812), Viewport("wide", 1440, 900)),
        ),
        design_capture_command="shoot {target}",
        secret="secret",
        executor=render,
    )


def _capture(session: MockSessionWithManifest, workspace: FsWorkspace, marker: bytes) -> str:
    result = _take(workspace, marker)
    register_media_capture_result(session.media_manifest, workspace=workspace, result=result)
    return result.cells[0].uri


def _open(session: MockSessionWithManifest, workspace: FsWorkspace, uri: str) -> ToolResult:
    return handle_read_media(session, workspace, {"path": uri})


def _picture(result: ToolResult) -> bytes:
    block = result.content[0]
    assert isinstance(block, ImageContent), result.content
    return base64.b64decode(block.data)


def _error(result: ToolResult) -> str:
    assert result.is_error is True
    return str(result.content[0])


def _copy(workspace: FsWorkspace, uri: str) -> Path:
    return workspace.root / ".agent/tmp/media" / uri.rsplit("/", maxsplit=1)[-1]


def _registry(workspace: FsWorkspace) -> Path:
    return workspace.root / ".agent/tmp/media_registry.json"


def _rows(workspace: FsWorkspace) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = json.loads(_registry(workspace).read_text())["artifacts"]
    return rows


def _row(number: int, cache_path: str | None = None, *, kind: str = "capture") -> dict[str, str]:
    artifact_id = str(UUID(int=number))
    return {
        "artifact_id": artifact_id,
        "uri": f"ralph://media/{artifact_id}",
        "mime_type": "image/png",
        "title": "old.png",
        "modality": "image",
        "source_path": "",
        "cache_path": cache_path or f".agent/tmp/media/{artifact_id}",
        "identity_key": f"{kind}:{artifact_id}",
    }


def _fill(workspace: FsWorkspace, rows: list[dict[str, str]]) -> None:
    for row in rows:
        workspace.write(row["cache_path"], "old")
    workspace.write(
        ".agent/tmp/media_registry.json", json.dumps({"schema_version": "2", "artifacts": rows})
    )


@NewSession
def test_each_handle_keeps_showing_the_picture_it_was_given_for(
    workspace: FsWorkspace, new_session: Callable[[], MockSessionWithManifest]
) -> None:
    session = new_session()
    before = _capture(session, workspace, _BEFORE)
    after = _capture(session, workspace, _AFTER)

    for reader in (session, new_session()):
        assert _picture(_open(reader, workspace, before)) == _png(_BEFORE)
        assert _picture(_open(reader, workspace, after)) == _png(_AFTER)


@NewSession
def test_a_missing_copy_is_an_error_and_never_the_newer_picture(
    workspace: FsWorkspace, new_session: Callable[[], MockSessionWithManifest]
) -> None:
    session = new_session()
    before = _capture(session, workspace, _BEFORE)
    _capture(session, workspace, _AFTER)
    _copy(workspace, before).unlink()

    for reader in (session, new_session()):
        for arguments in ({"path": before}, {"path": before, "format": "metadata"}):
            text = _error(handle_read_media(reader, workspace, arguments))
            assert "is gone" in text
            assert "never a pre-change one" in text
            assert "visual-captures" not in text


@NewSession
def test_a_mistyped_handle_is_not_called_expired(
    workspace: FsWorkspace, new_session: Callable[[], MockSessionWithManifest]
) -> None:
    uri = _capture(new_session(), workspace, _BEFORE)
    mistyped = uri[:-1] + ("0" if uri[-1] != "0" else "1")

    text = _error(_open(new_session(), workspace, mistyped))

    assert "Compare it character by character" in text
    assert "expired" not in text


@NewSession
def test_the_257th_row_removes_the_oldest_row_and_its_copy_only(
    workspace: FsWorkspace, new_session: Callable[[], MockSessionWithManifest]
) -> None:
    old = [_row(number, kind="payload") for number in range(_BOUND)]
    _fill(workspace, old)
    (workspace.root / "doc.pdf").write_bytes(b"%PDF-1.4")

    handle_read_media(_claude(), workspace, {"path": "doc.pdf"})

    rows = _rows(workspace)
    assert rows[:-1] == old[1:]
    assert rows[-1]["title"] == "doc.pdf"
    assert {path.name for path in (workspace.root / ".agent/tmp/media").iterdir()} == {
        row["artifact_id"] for row in rows
    }
    for arguments in ({"path": old[0]["uri"]}, {"path": old[0]["uri"], "format": "metadata"}):
        assert "has expired" in _error(handle_read_media(new_session(), workspace, arguments))


def test_captures_push_out_older_captures_and_never_a_document(workspace: FsWorkspace) -> None:
    (workspace.root / "doc.pdf").write_bytes(b"%PDF-1.4")
    session = _claude()
    handle_read_media(session, workspace, {"path": "doc.pdf"})
    document = _rows(workspace)[0]
    first = _capture(session, workspace, _BEFORE)
    later = [_row(number) for number in range(2000)]
    workspace.write(
        ".agent/tmp/media_registry.json", json.dumps({"artifacts": [*_rows(workspace), *later]})
    )

    _capture(session, workspace, _AFTER)

    rows = _rows(workspace)
    assert rows[0] == document
    assert len(rows) == 1 + _BOUND
    assert _copy(workspace, document["uri"]).is_file()
    assert _open(_claude(), workspace, document["uri"]).is_error is False
    assert "has expired" in _error(_open(_claude(), workspace, first))


def _read_resource(workspace: FsWorkspace, uri: str) -> JsonRpcResponse:
    session = AgentSession(
        session_id="reader",
        run_id="run",
        drain="development_analysis",
        capabilities={"media.read"},
        model_identity=MultimodalModelIdentity(provider="claude", model_id="claude"),
    )
    server = McpServer(session, workspace, build_ralph_tool_registry(session, workspace))
    response, _state = server.handle_request(
        JsonRpcRequest(jsonrpc="2.0", method="resources/read", params={"uri": uri}, msg_id=1),
        ServerState.RUNNING,
    )
    return response


def test_the_resource_reader_tells_kept_gone_expired_and_unknown_handles_apart(
    workspace: FsWorkspace,
) -> None:
    oldest = _row(0)
    _fill(workspace, [oldest, *(_row(number) for number in range(1, _BOUND))])
    session = _claude()
    kept = _capture(session, workspace, _BEFORE)
    gone = _capture(session, workspace, _AFTER)
    _copy(workspace, gone).unlink()

    assert base64.b64encode(_png(_BEFORE)).decode() in str(_read_resource(workspace, kept).result)
    assert "never a pre-change one" in str(_read_resource(workspace, gone).error)
    assert "has expired" in str(_read_resource(workspace, oldest["uri"]).error)
    unknown = f"ralph://media/{UUID(int=_BOUND)}"
    assert "is not available" in str(_read_resource(workspace, unknown).error)


def test_a_copy_that_a_kept_row_still_names_is_not_removed(workspace: FsWorkspace) -> None:
    shared = ".agent/tmp/media/shared"
    _fill(workspace, [_row(number, shared) for number in range(_BOUND)])

    _capture(_claude(), workspace, _BEFORE)

    assert (workspace.root / shared).is_file()


@pytest.mark.parametrize("elsewhere", ["src/app.py", ".agent/tmp/media/../../PROMPT.md"])
def test_a_row_cannot_have_a_file_outside_the_copies_removed(
    workspace: FsWorkspace, elsewhere: str
) -> None:
    (workspace.root / ".agent/tmp/media").mkdir(parents=True)
    _fill(workspace, [_row(0, elsewhere), *(_row(number) for number in range(1, _BOUND))])

    _capture(_claude(), workspace, _BEFORE)

    assert (workspace.root / elsewhere).is_file()


def test_reading_a_file_again_leaves_one_copy(workspace: FsWorkspace) -> None:
    session = _claude()
    for content in (b"%PDF-1", b"%PDF-2"):
        (workspace.root / "doc.pdf").write_bytes(content)
        handle_read_media(session, workspace, {"path": "doc.pdf"})

    copies = list((workspace.root / ".agent/tmp/media").iterdir())
    assert [copy.read_bytes() for copy in copies] == [b"%PDF-2"]


def test_a_picture_replaced_before_it_is_kept_is_refused(workspace: FsWorkspace) -> None:
    result = _take(workspace, _BEFORE)
    _take(workspace, _AFTER)
    session = _claude()

    with pytest.raises(MediaCaptureError, match="another capture replaced"):
        register_media_capture_result(session.media_manifest, workspace=workspace, result=result)

    assert session.media_manifest.is_empty()
    assert not _registry(workspace).exists()


class _ReadsTogether(FsWorkspace):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._both_have_read = threading.Barrier(2)

    def read(self, path: str) -> str:
        content = super().read(path)
        with contextlib.suppress(threading.BrokenBarrierError):
            self._both_have_read.wait(timeout=0.1)
        return content


def test_captures_registered_at_the_same_time_all_keep_their_row(workspace: FsWorkspace) -> None:
    _fill(workspace, [])
    results = [_take(workspace, _BEFORE) for _ in range(2)]
    together = _ReadsTogether(workspace.root)

    def register(result: MediaCaptureResult) -> None:
        register_media_capture_result(MediaManifest(), workspace=together, result=result)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(register, results))

    assert {row["uri"] for row in _rows(workspace)} == {
        cell.uri for result in results for cell in result.cells
    }


def test_a_crash_while_the_registry_is_written_keeps_the_old_one(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = _capture(_claude(), workspace, _BEFORE)

    def die_halfway(
        backend: PathFileBackend, path: Path, content: str, *, encoding: str = "utf-8"
    ) -> None:
        path.write_text(content[: len(content) // 2], encoding=encoding)
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(PathFileBackend, "write_text", die_halfway)
        with pytest.raises(KeyboardInterrupt):
            _capture(_claude(), workspace, _AFTER)

    assert _picture(_open(_claude(), workspace, kept)) == _png(_BEFORE)
