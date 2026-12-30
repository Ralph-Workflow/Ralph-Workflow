from __future__ import annotations

import json
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.explore.dirty_paths import (
    NoOpExploreIndex,
    build_sqlite_index_handle,
    mark_path,
    mark_paths,
    resolve_explore_index,
)
from ralph.mcp.explore.pipeline import DEFAULT_TIMEOUT_MS, ReindexOptions, reindex
from ralph.mcp.explore.store import ExploreStore
from ralph.mcp.tools.workspace._write_handlers import (
    handle_append_file,
    handle_copy_file,
    handle_create_directory,
    handle_delete_path,
    handle_edit_file,
    handle_move_file,
    handle_write_file,
)
from ralph.workspace import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.mcp.tools.coordination import ToolResult

pytestmark = pytest.mark.timeout_seconds(5)


class _FakeSession:
    def __init__(self, explore_index: object | None) -> None:
        self.explore_index = explore_index

    def check_capability(self, capability: str) -> object:
        return {"status": "approved", "capability": capability}

    def check_edit_area(self, path: str) -> object:
        return {"status": "approved", "path": path}


class _Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root

    def write(self, path: str, content: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def read(self, path: str) -> str:
        return (self.root / path).read_text()

    def append(self, path: str, content: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a") as fp:
            fp.write(content)

    def move(self, src: str, dest: str, *, overwrite: bool) -> None:
        s = self.root / src
        d = self.root / dest
        d.parent.mkdir(parents=True, exist_ok=True)
        s.rename(d)

    def copy(self, src: str, dest: str, *, overwrite: bool) -> None:
        s = self.root / src
        d = self.root / dest
        d.parent.mkdir(parents=True, exist_ok=True)
        d.write_bytes(s.read_bytes())

    def delete(self, path: str, *, recursive: bool) -> None:
        import shutil

        target = self.root / path
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()

    def mkdirs(self, path: str) -> None:
        (self.root / path).mkdir(parents=True, exist_ok=True)

    def exists(self, path: str) -> bool:
        return (self.root / path).exists()


def _decode(result) -> dict[str, object]:
    payload = result.content[0].text
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return {"text": payload}


def test_handle_write_file_marks_dirty(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws"
    workspace_root.mkdir()
    (workspace_root / "a.py").write_text("x = 1\n")

    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        index = build_sqlite_index_handle(store)
        session = _FakeSession(index)
        result = handle_write_file(
            session,
            _Workspace(workspace_root),
            {"path": "a.py", "content": "x = 2\n"},
        )
        payload = _decode(result)
        assert payload["path"] == "a.py"
        assert payload["bytes_written"] == 6
        assert payload["status"] == "ok"
        assert payload["index_used"] is True
        assert payload["changed_paths"] == ["a.py"]
        assert "stale_paths_count" in payload
        assert "reindex_in_progress" in payload
        assert store.peek_dirty_paths() == ["a.py"]
    finally:
        store.close()


def test_mutation_freshness_reports_deleted_index_rows(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws"
    workspace_root.mkdir()
    deleted_path = workspace_root / "deleted.py"
    deleted_path.write_text("value = 1\n")

    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        reindex(store, workspace_root, options=ReindexOptions(timeout_ms=DEFAULT_TIMEOUT_MS))
        deleted_path.unlink()
        reindex(store, workspace_root, options=ReindexOptions(timeout_ms=DEFAULT_TIMEOUT_MS))

        result = handle_write_file(
            _FakeSession(build_sqlite_index_handle(store)),
            _Workspace(workspace_root),
            {"path": "replacement.py", "content": "value = 2\n"},
        )

        payload = _decode(result)
        assert payload["stale_paths_count"] == 0
        assert payload["dirty_paths_count"] == 1
        assert payload["is_stale"] is True
    finally:
        store.close()


def test_handle_write_file_returns_plain_text_without_index(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws"
    workspace_root.mkdir()
    session = _FakeSession(None)
    result = handle_write_file(
        session,
        _Workspace(workspace_root),
        {"path": "a.py", "content": "x = 2\n"},
    )
    text = result.content[0].text
    assert "Successfully wrote" in text
    assert "a.py" in text


def test_handle_edit_file_marks_dirty(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws"
    workspace_root.mkdir()
    (workspace_root / "a.py").write_text("hello world\n")

    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        session = _FakeSession(build_sqlite_index_handle(store))
        result = handle_edit_file(
            session,
            _Workspace(workspace_root),
            {
                "path": "a.py",
                "edits": [{"oldText": "hello", "newText": "goodbye"}],
            },
        )
        payload = _decode(result)
        assert payload["status"] == "applied"
        assert payload["index_used"] is True
        assert store.peek_dirty_paths() == ["a.py"]
    finally:
        store.close()


def test_handle_append_file_marks_dirty(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws"
    workspace_root.mkdir()
    (workspace_root / "a.py").write_text("a\n")

    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        session = _FakeSession(build_sqlite_index_handle(store))
        result = handle_append_file(
            session,
            _Workspace(workspace_root),
            {"path": "a.py", "content": "b\n"},
        )
        payload = _decode(result)
        assert payload["path"] == "a.py"
        assert payload["index_used"] is True
        assert store.peek_dirty_paths() == ["a.py"]
    finally:
        store.close()


def test_handle_create_directory_marks_dirty(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws"
    workspace_root.mkdir()

    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        session = _FakeSession(build_sqlite_index_handle(store))
        result = handle_create_directory(
            session,
            _Workspace(workspace_root),
            {"path": "new_dir"},
        )
        payload = _decode(result)
        assert payload["created"] is True
        assert payload["index_used"] is True
        assert store.peek_dirty_paths() == ["new_dir"]
    finally:
        store.close()


def test_handle_move_file_marks_both_paths(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws"
    workspace_root.mkdir()
    (workspace_root / "a.py").write_text("x")

    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        session = _FakeSession(build_sqlite_index_handle(store))
        result = handle_move_file(
            session,
            _Workspace(workspace_root),
            {"src": "a.py", "dest": "b.py"},
        )
        payload = _decode(result)
        assert payload["src"] == "a.py"
        assert payload["dest"] == "b.py"
        dirty = sorted(store.peek_dirty_paths())
        assert dirty == ["a.py", "b.py"]
    finally:
        store.close()


@pytest.mark.timeout_seconds(5)
def test_handle_copy_file_marks_dest(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws"
    workspace_root.mkdir()
    (workspace_root / "a.py").write_text("x")

    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        session = _FakeSession(build_sqlite_index_handle(store))
        result = handle_copy_file(
            session,
            _Workspace(workspace_root),
            {"src": "a.py", "dest": "b.py"},
        )
        payload = _decode(result)
        assert payload["dest"] == "b.py"
        assert store.peek_dirty_paths() == ["b.py"]
    finally:
        store.close()


def test_handle_delete_path_marks_dirty(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws"
    workspace_root.mkdir()
    (workspace_root / "a.py").write_text("x")

    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        session = _FakeSession(build_sqlite_index_handle(store))
        result = handle_delete_path(
            session,
            _Workspace(workspace_root),
            {"path": "a.py"},
        )
        payload = _decode(result)
        assert payload["deleted"] is True
        assert store.peek_dirty_paths() == ["a.py"]
    finally:
        store.close()


def test_failed_write_does_not_mark_dirty(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws"
    workspace_root.mkdir()

    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        session = _FakeSession(build_sqlite_index_handle(store))
        from ralph.mcp.tools.coordination import InvalidParamsError

        with suppress(InvalidParamsError):
            handle_write_file(
                session,
                _Workspace(workspace_root),
                {"content": "x"},
            )
        assert store.peek_dirty_paths() == []
    finally:
        store.close()


def test_resolve_explore_index_returns_none_when_absent() -> None:
    class _S:
        pass

    assert resolve_explore_index(_S()) is None


def test_resolve_explore_index_returns_handle_when_set() -> None:
    sentinel = object()
    assert resolve_explore_index(_FakeSession(sentinel)) is sentinel


def test_noop_explore_index_mark_dirty_is_silent() -> None:
    noop = NoOpExploreIndex()
    noop.mark_dirty(["a.py"], source_tool="write_file")


def test_mark_path_helper_normalizes() -> None:
    noop = NoOpExploreIndex()
    mark_path(noop, path="./a.py", source_tool="write_file")
    mark_paths(noop, paths=["./a.py", "b.py"], source_tool="write_file")


def test_reindex_preserves_failed_dirty_paths(tmp_path: Path) -> None:
    from ralph.mcp.explore.pipeline import (
        DEFAULT_TIMEOUT_MS,
        ReindexOptions,
        reindex,
    )

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "good.py").write_text("x = 1\n")
    (workspace / "bad.py").write_text("y = 2\n")

    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        reindex(
            store,
            workspace,
            options=ReindexOptions(timeout_ms=DEFAULT_TIMEOUT_MS),
        )
        store.mark_dirty("good.py", reason="write", source_tool="write_file")
        store.mark_dirty("bad.py", reason="write", source_tool="write_file")
        (workspace / "bad.py").rmdir() if (workspace / "bad.py").is_dir() else None
        (workspace / "bad.py").unlink()
        (workspace / "bad.py").mkdir()

        reindex(
            store,
            workspace,
            options=ReindexOptions(timeout_ms=DEFAULT_TIMEOUT_MS),
        )
        remaining = sorted(store.peek_dirty_paths())
        assert "bad.py" in remaining, f"failed path should remain in queue, got {remaining!r}"
        assert "good.py" not in remaining, f"processed path should be removed, got {remaining!r}"
    finally:
        store.close()


@pytest.mark.parametrize(
    ("handler", "extra", "expected"),
    [
        (handle_write_file, {"content": "new\n"}, "new\n"),
        (handle_append_file, {"content": "more\n"}, "old\nmore\n"),
        (handle_edit_file, {"edits": [{"oldText": "old", "newText": "new"}]}, "new\n"),
        (handle_delete_path, {}, None),
    ],
)
@pytest.mark.parametrize("spelling", ["{root}/docs/a.md", "docs/../docs/a.md"])
def test_a_mutation_that_landed_reports_success_for_every_path_spelling(
    tmp_path: Path,
    handler: Callable[..., ToolResult],
    extra: dict[str, object],
    expected: str | None,
    spelling: str,
) -> None:
    target = tmp_path / "docs" / "a.md"
    target.parent.mkdir()
    target.write_text("old\n")
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    session = _FakeSession(build_sqlite_index_handle(store))

    result = handler(
        session, FsWorkspace(tmp_path), {"path": spelling.format(root=tmp_path), **extra}
    )

    assert result.is_error is False
    assert (target.read_text() if target.exists() else None) == expected
    assert "docs/a.md" in store.peek_dirty_paths()


def test_a_write_outside_the_indexed_root_succeeds_without_marking_the_index(
    tmp_path: Path,
) -> None:
    root, other = tmp_path / "root", tmp_path / "other"
    root.mkdir()
    other.mkdir()
    store = ExploreStore(root / ".agent" / "ralph-explore")
    session = _FakeSession(build_sqlite_index_handle(store))

    result = handle_write_file(
        session,
        FsWorkspace(root, allowed_roots=(root, other)),
        {"path": str(other / "b.md"), "content": "b\n"},
    )

    assert result.is_error is False
    assert (other / "b.md").read_text() == "b\n"
    assert list(store.peek_dirty_paths()) == []
