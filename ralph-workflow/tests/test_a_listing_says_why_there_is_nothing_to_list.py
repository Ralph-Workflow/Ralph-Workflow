from __future__ import annotations

import json
import os
import shutil
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.tool_error import ToolError
from ralph.mcp.tools.workspace import (
    WORKSPACE_READ_CAPABILITY,
    handle_directory_tree,
    handle_list_directory,
    handle_list_directory_recursive,
    listed_paths,
)
from ralph.mcp.tools.workspace.searchable_files import SearchableFiles
from ralph.workspace.fs import FsWorkspace
from tests.mock_session import MockSession

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

type _Listing = Callable[[Path, str], str]


def _flat(root: Path, path: str) -> str:
    session = MockSession(WORKSPACE_READ_CAPABILITY)
    return handle_list_directory(session, FsWorkspace(root), {"path": path}).content[0].text


def _flat_recursive(root: Path, path: str) -> str:
    session = MockSession(WORKSPACE_READ_CAPABILITY)
    params: dict[str, object] = {"path": path, "recursive": True}
    return handle_list_directory(session, FsWorkspace(root), params).content[0].text


def _recursive(root: Path, path: str) -> str:
    session = MockSession(WORKSPACE_READ_CAPABILITY)
    found = handle_list_directory_recursive(session, FsWorkspace(root), {"path": path})
    return found.content[0].text


def _tree(root: Path, path: str) -> str:
    session = MockSession(WORKSPACE_READ_CAPABILITY)
    return handle_directory_tree(session, FsWorkspace(root), {"path": path}).content[0].text


_LISTS = [_flat, _flat_recursive, _recursive]
_ALL = [*_LISTS, _tree]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        listed_paths, "files_to_search", lambda *_args, **_limits: pytest.fail("asked git")
    )
    (tmp_path / "app" / "empty").mkdir(parents=True)
    (tmp_path / "app" / "main.py").write_text("x", encoding="utf-8")
    return tmp_path


def _refusal(listing: _Listing, root: Path, path: str) -> str:
    with pytest.raises(ToolError) as refused:
        listing(root, path)
    return str(refused.value)


@pytest.mark.parametrize("listing", _ALL)
@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("app/gone/deep", "does not exist. The nearest folder above it that does is 'app'."),
        ("gone", "does not exist. The nearest folder above it that does is '.'."),
        ("app/main.py/deep", "does not exist: 'app/main.py' is a file, not a folder."),
        ("app/lost", "is a link to 'nowhere', which does not exist."),
    ],
)
def test_a_missing_path_is_an_error_that_says_where_to_look(
    project: Path, listing: _Listing, path: str, reason: str
) -> None:
    (project / "app" / "lost").symlink_to("nowhere")

    assert _refusal(listing, project, path) == f"Path {path!r} {reason}"


@pytest.mark.parametrize("listing", _LISTS)
def test_a_file_is_to_be_read_and_a_pipe_is_not(project: Path, listing: _Listing) -> None:
    os.mkfifo(project / "pipe")

    told = _refusal(listing, project, "app/main.py")

    assert told.startswith("Path 'app/main.py' is a file. Read it with ")
    assert "read_file" in told
    assert _refusal(listing, project, "pipe") == "Path 'pipe' is not a folder."


@pytest.mark.parametrize("path", ["app/main.py", "pipe"])
def test_the_tree_of_a_file_is_that_file_without_asking_git(project: Path, path: str) -> None:
    os.mkfifo(project / "pipe")

    assert json.loads(_tree(project, path)) == {
        "name": path.rpartition("/")[2],
        "type": "file",
        "path": path,
    }


@pytest.mark.parametrize("listing", _ALL)
def test_a_folder_that_may_not_be_read_is_not_called_empty(
    tmp_path: Path, listing: _Listing, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _locked(_workspace: FsWorkspace, path: str) -> list[str]:
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(FsWorkspace, "list_dir", _locked)
    (tmp_path / "app").mkdir()

    assert "Permission denied" in _refusal(listing, tmp_path, "app")


def test_a_folder_deleted_while_git_is_asked_is_not_called_a_file(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _deleted(*_args: object) -> SearchableFiles:
        shutil.rmtree(project / "app")
        return SearchableFiles(None)

    monkeypatch.setattr(listed_paths, "files_to_search", _deleted)

    assert "'app' does not exist" in _refusal(_tree, project, "app")


@pytest.mark.parametrize("listing", _ALL)
def test_a_folder_that_may_not_be_entered_is_not_called_missing(
    project: Path, listing: _Listing, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ralph.mcp.tools.workspace import folder_entries

    class _Locked:
        def stat(self, path: Path) -> os.stat_result:
            raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(folder_entries, "DEFAULT_FILE_BACKEND", _Locked())
    monkeypatch.setattr(FsWorkspace, "is_dir", _Locked.stat)

    assert _refusal(listing, project, "app/x") == (
        "Path 'app/x' could not be read: Permission denied."
    )


@pytest.mark.parametrize("listing", _ALL)
def test_a_path_outside_the_project_tells_nothing_about_it(
    project: Path, listing: _Listing
) -> None:
    for path in ("../there", "/app", "/etc/hostname", "/etc/none"):
        told = _refusal(listing, project, path)
        assert "outside workspace root" in told
        assert "does not exist" not in told


@pytest.mark.parametrize("listing", _ALL)
def test_an_empty_folder_is_listed_as_empty(tmp_path: Path, listing: _Listing) -> None:
    (tmp_path / "empty").mkdir()

    assert "deleted" not in listing(tmp_path, "gone/../empty")


@pytest.mark.parametrize("listing", _ALL)
@pytest.mark.parametrize("gone", ["app", "app/empty"])
def test_a_folder_deleted_during_the_listing_is_not_called_empty(
    tmp_path: Path, listing: _Listing, gone: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app" / "empty").mkdir(parents=True)
    list_dir = FsWorkspace.list_dir

    def _deleted_first(workspace: FsWorkspace, path: str) -> list[str]:
        if path == gone:
            shutil.rmtree(tmp_path / gone)
        return list_dir(workspace, path)

    monkeypatch.setattr(FsWorkspace, "list_dir", _deleted_first)

    if gone == "app":
        assert "'app' does not exist" in _refusal(listing, tmp_path, "app")
    elif listing is _flat:
        assert "[DIR] app/empty" in listing(tmp_path, "app")
    else:
        assert "was deleted while it was being listed" in listing(tmp_path, "app")
