from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

from ralph.git.git_file_list import GitFileList
from ralph.git.git_operation_error import GitOperationError
from ralph.mcp.tools.tool_error import ToolError
from ralph.mcp.tools.workspace import (
    WORKSPACE_READ_CAPABILITY,
    handle_directory_tree,
    handle_list_directory_recursive,
    listed_paths,
    searchable_files,
)
from ralph.mcp.tools.workspace.directory_tree import build_directory_tree, shortened_tree
from ralph.workspace.fs import FsWorkspace
from tests.mock_session import MockSession
from tests.test_pending_merge_commit_recovery import _git

if TYPE_CHECKING:
    from pathlib import Path

_LISTED = ("app/main.py", "app/new.py", "README")
_IGNORED = ("tmp/deep/a.log", "app/cache/b.bin", "app/main.pyc", ".env")
_GIT_IGNORES = frozenset({"tmp", "app/cache", "app/main.pyc", ".env"})


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in (*_LISTED, *_IGNORED):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x", encoding="utf-8")
    (tmp_path / "empty").mkdir()
    (tmp_path / ".git").mkdir()

    def _list(folder: Path, *, timeout_s: float | None = None) -> GitFileList:
        assert timeout_s is not None and folder == tmp_path
        return GitFileList(frozenset(_LISTED), ())

    monkeypatch.setattr(searchable_files, "files_git_does_not_ignore", _list)
    monkeypatch.setattr(
        searchable_files, "git_ignores_folder", lambda folder, **_limit: folder.name == "tmp"
    )
    monkeypatch.setattr(listed_paths, "paths_git_ignores", lambda _folder, **_limit: _GIT_IGNORES)
    return tmp_path


def _tree(root: Path, **params: object) -> dict[str, object]:
    session = MockSession(WORKSPACE_READ_CAPABILITY)
    result = handle_directory_tree(session, FsWorkspace(root), {"path": ".", **params})
    tree: dict[str, object] = json.loads(result.content[0].text)
    return tree


def _recursive(root: Path, path: str = ".") -> list[str]:
    session = MockSession(WORKSPACE_READ_CAPABILITY)
    result = handle_list_directory_recursive(session, FsWorkspace(root), {"path": path})
    return [line.strip() for line in result.content[0].text.splitlines()[1:]]


def _nodes(node: dict[str, object]) -> dict[str, str]:
    found = {str(node["path"]): str(node.get("note", ""))}
    for child in node.get("children", []):
        found.update(_nodes(child))
    return found


def test_an_ignored_folder_is_named_but_not_opened(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    list_dir = FsWorkspace.list_dir

    def _noted(workspace: FsWorkspace, path: str) -> list[str]:
        opened.append(path)
        return list_dir(workspace, path)

    monkeypatch.setattr(FsWorkspace, "list_dir", _noted)

    assert _nodes(_tree(project)) == {
        "": "ignored files, not listed: .env",
        "README": "",
        "app": "ignored files, not listed: main.pyc",
        "app/cache": "ignored, not listed",
        "app/main.py": "",
        "app/new.py": "",
        "empty": "",
        "tmp": "ignored, not listed",
    }
    assert _recursive(project) == [
        "[DIR] .git",
        "[FILE] README",
        "[DIR] app",
        "[DIR] app/cache (ignored, not listed)",
        "[FILE] app/main.py",
        "[FILE] app/new.py",
        "(ignored files, not listed: main.pyc)",
        "[DIR] empty",
        "[DIR] tmp (ignored, not listed)",
        "(ignored files, not listed: .env)",
    ]
    assert "tmp/deep" not in opened


def test_a_link_to_a_folder_is_not_called_ignored(project: Path) -> None:
    (project / "link").symlink_to("app", target_is_directory=True)

    assert _nodes(_tree(project))["link"] == "link to a folder, not listed"
    assert "[DIR] link (link to a folder, not listed)" in _recursive(project)


def test_a_folder_that_cannot_be_read_does_not_stop_the_listing(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    list_dir = FsWorkspace.list_dir

    def _refused(workspace: FsWorkspace, path: str) -> list[str]:
        if path == "empty":
            raise PermissionError(path)
        return list_dir(workspace, path)

    monkeypatch.setattr(FsWorkspace, "list_dir", _refused)

    assert _nodes(_tree(project))["empty"] == "could not be read"
    lines = _recursive(project)
    assert lines[lines.index("[DIR] empty") + 1] == "(could not be read)"


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_only_what_git_ignores_is_called_ignored(tmp_git_repo: Path) -> None:
    for folder in ("new/inner/empty", "pkg/node_modules/x", "logs/old", "cache", "nested"):
        (tmp_git_repo / folder).mkdir(parents=True)
    for file in ("pkg/node_modules/x/i.js", "logs/old/1.txt", "cache/a.bin", "logs/kept.txt"):
        (tmp_git_repo / file).touch()
    os.mkfifo(tmp_git_repo / "pipe")
    (tmp_git_repo / ".gitignore").write_text("node_modules/\nlogs/\n*.bin\n", encoding="utf-8")
    _git(tmp_git_repo, "add", "--force", ".gitignore", "logs/kept.txt")
    _git(tmp_git_repo / "nested", "init", "-q")
    (tmp_git_repo / "nested/.gitignore").write_text("*.log\n", encoding="utf-8")
    (tmp_git_repo / "nested/a.log").touch()

    nodes = _nodes(_tree(tmp_git_repo))

    assert {path: note for path, note in nodes.items() if note} == {
        "cache": "ignored files, not listed: a.bin",
        "logs/old": "ignored, not listed",
        "nested": "ignored files, not listed: a.log",
    }
    assert {"new/inner/empty", "pkg", "pipe", "logs/kept.txt", "nested/.gitignore"} <= set(nodes)
    lines = _recursive(tmp_git_repo)
    assert {"[DIR] new/inner/empty", "[FILE] pipe", "[DIR] logs/old (ignored, not listed)"} <= set(
        lines
    )


def test_an_ignored_folder_given_as_path_is_listed(project: Path) -> None:
    assert set(_nodes(_tree(project, path="tmp"))) == {"tmp", "tmp/deep", "tmp/deep/a.log"}
    assert _recursive(project, "tmp") == ["[DIR] tmp/deep", "[FILE] tmp/deep/a.log"]


def test_everything_is_listed_when_git_gives_no_answer(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fails(_folder: Path, **_limit: object) -> GitFileList:
        raise GitOperationError("ls-files", "broken")

    monkeypatch.setattr(searchable_files, "files_git_does_not_ignore", _fails)

    assert {*_LISTED, *_IGNORED} <= set(_nodes(_tree(project)))
    assert "[FILE] tmp/deep/a.log" in _recursive(project)
    assert str(_tree(project)["note"]).startswith("Files excluded by .gitignore may be listed:")
    assert _recursive(project)[-1].startswith("(Files excluded by .gitignore may be listed:")


def test_nothing_is_called_ignored_when_git_does_not_say_what_it_ignores(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fails(_folder: Path, **_limit: object) -> frozenset[str]:
        raise GitOperationError("ls-files", "broken")

    monkeypatch.setattr(listed_paths, "paths_git_ignores", _fails)

    nodes = _nodes(_tree(project))

    assert nodes["tmp"] == nodes["empty"] == "not in git's list, not listed"
    assert nodes["app"] == "files not in git's list: main.pyc"
    assert "[DIR] tmp (not in git's list, not listed)" in _recursive(project)


def test_a_given_folder_that_cannot_be_read_is_an_error(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refused(_workspace: FsWorkspace, path: str) -> list[str]:
        raise PermissionError(path)

    monkeypatch.setattr(FsWorkspace, "list_dir", _refused)

    with pytest.raises(ToolError, match="Failed to list directory 'tmp'"):
        _recursive(project, "tmp")


def test_a_depth_limit_ends_the_tree(project: Path) -> None:
    assert set(_nodes(_tree(project, max_depth=1))) == {"", "README", "app", "empty", "tmp"}
    assert "app/main.py" in _nodes(_tree(project, max_depth=2))


def test_many_ignored_files_are_counted(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    names = [f"app/z{number}.pyc" for number in range(8)]
    for name in names:
        (project / name).touch()
    monkeypatch.setattr(
        listed_paths, "paths_git_ignores", lambda _folder, **_limit: _GIT_IGNORES.union(names)
    )

    note = _nodes(_tree(project))["app"]

    assert note == "ignored files, not listed: main.pyc, z0.pyc, z1.pyc, z2.pyc, z3.pyc and 4 more"


def test_a_large_tree_says_what_it_leaves_out(tmp_path: Path) -> None:
    for folder in ("a", "b"):
        (tmp_path / folder / "deep").mkdir(parents=True)
        for number in range(600):
            (tmp_path / folder / "deep" / f"{number}.py").touch()
    (tmp_path / "a/deep/inner").mkdir()
    (tmp_path / "a/deep/inner/one.py").touch()

    tree = _tree(tmp_path)

    assert tree["truncated"] is True
    assert "directory_tree with such a folder as path" in str(tree["next_step"])
    assert _nodes(tree) | {"": ""} == {
        "": "",
        "a": "",
        "a/deep": "602 entries not listed",
        "b": "",
        "b/deep": "600 entries not listed",
    }
    assert len(_nodes(_tree(tmp_path, path="a/deep"))) == 603


def test_a_folder_with_too_many_entries_shows_the_first_ones(tmp_path: Path) -> None:
    for number in range(1_003):
        (tmp_path / f"{number:04}.py").touch()
    (tmp_path / "0000").mkdir()
    (tmp_path / "0000/inner.py").touch()

    tree = _tree(tmp_path)

    nodes = _nodes(tree)
    assert list(nodes)[1:3] == ["0000", "0000.py"]
    assert list(nodes)[-1] == "0998.py"
    assert nodes[""] == "4 entries not listed"
    assert nodes["0000"] == "1 entries not listed"
    assert tree["truncated"] is True
    assert "search_files" in str(tree["next_step"])


def test_a_shortened_folder_keeps_its_note_about_ignored_files(project: Path) -> None:
    (project / "app/more").mkdir()

    short = shortened_tree(build_directory_tree(FsWorkspace(project), ".", None, ()), most=5)

    assert _nodes(short)["app"] == "ignored files, not listed: main.pyc; 4 entries not listed"
