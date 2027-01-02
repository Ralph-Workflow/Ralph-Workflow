from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from git import Repo

from ralph.mcp.tools.coordination import InvalidParamsError
from ralph.mcp.tools.git_read import handle_git_diff, handle_git_log, handle_git_show
from ralph.workspace.fs import FsWorkspace
from tests.mock_session import MockSession

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.mcp.tools.coordination import ToolResult

    type Read = Callable[..., ToolResult]

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_SESSION = MockSession({"GitStatusRead", "GitDiffRead"})
_ALL = pytest.mark.parametrize("read", [handle_git_diff, handle_git_log, handle_git_show])


@pytest.fixture
def root(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    (workspace / "sub").mkdir(parents=True)
    repo = Repo.init(workspace)
    with repo.config_writer() as writer:
        writer.set_value("user", "name", "Test User")
        writer.set_value("user", "email", "test@example.com")
    for name, message in (("sub/a", "first a"), ("b", "only b"), ("sub/a", "second a")):
        (workspace / name).write_text(message)
        repo.index.add([name])
        repo.index.commit(message)
    (workspace / "sub" / "a").write_text("work a")
    (workspace / "b").write_text("work b")
    return workspace


def _read(read: Read, root: Path, **params: object) -> str:
    result = read(_SESSION, FsWorkspace(root), params)
    assert result.is_error is False
    return str(result.content[0].text)


@pytest.mark.parametrize(
    "path", ["sub/a", "./sub/../sub/a", "{root}/sub/a", '["sub/a"]', ["sub/a"]]
)
def test_the_log_of_one_file_has_only_its_commits(root: Path, path: str | list[str]) -> None:
    given = path.format(root=root) if isinstance(path, str) else path
    text = _read(handle_git_log, root, path=given)
    assert "first a" in text
    assert "second a" in text
    assert "only b" not in text


@_ALL
@pytest.mark.parametrize("name", ["a,b.txt", "[id].tsx", "[a, b].txt", "[1]"])
def test_a_name_with_brackets_or_commas_stays_one_path(root: Path, read: Read, name: str) -> None:
    repo = Repo(root)
    for message in ("brackets one", "brackets two"):
        (root / name).write_text(message)
        repo.git.execute(["git", "--literal-pathspecs", "add", "--", name])
        repo.index.commit(message)
    (root / name).write_text("brackets work")
    text = _read(read, root, ref="HEAD", path=name)
    assert "brackets" in text
    assert "work b" not in text


@_ALL
def test_a_path_in_a_linked_repository_names_that_repository(root: Path, read: Read) -> None:
    linked = root / "linked"
    repo = Repo.init(linked)
    (linked / "c").write_text("first c")
    repo.index.add(["c"])
    repo.git.execute(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--message", "only c"]
    )
    (linked / "c").write_text("work c")

    (root / "shortcut").symlink_to("linked")
    for path in ("linked/c", "shortcut/c"):
        with pytest.raises(InvalidParamsError) as refused:
            _read(read, root, ref="HEAD", path=["b", path])
        assert (
            f"'{path}' belongs to another git repository. Pass cwd '{linked}' and path 'c'"
            in str(refused.value)
        )
    assert " c" in _read(read, root, ref="HEAD", path="c", cwd=str(linked))
    for path in ("linked", "."):
        _read(read, root, ref="HEAD", path=path)
    _read(read, root, ref="HEAD", path=".", cwd="linked")


@_ALL
def test_an_empty_git_folder_is_no_other_repository(root: Path, read: Read) -> None:
    (root / "folder" / ".git").mkdir(parents=True)

    assert "another git repository" not in _read(read, root, ref="HEAD", path="folder/file")


def test_a_log_starts_at_its_ref(root: Path) -> None:
    assert "second a" not in _read(handle_git_log, root, ref="HEAD~1")
    assert "first a" not in _read(handle_git_log, root, ref="HEAD~2..HEAD")
    summary = json.loads(_read(handle_git_log, root, ref="HEAD~1", path="sub", format="summary"))
    assert [commit["subject"] for commit in summary["commits"]] == ["first a"]


def test_a_ref_is_not_mistaken_for_a_file_of_that_name(root: Path) -> None:
    (root / "HEAD").write_text("")
    assert "second a" in _read(handle_git_log, root, ref="HEAD")
    assert "work b" in _read(handle_git_diff, root, ref="HEAD")


def test_a_diff_keeps_to_its_paths(root: Path) -> None:
    text = _read(handle_git_diff, root, path="sub")
    assert "work a" in text
    assert "work b" not in text
    both = _read(handle_git_diff, root, path=["b"], args=["--stat", "--", "sub/a"])
    assert "2 files changed" in both


def test_a_diff_compares_with_its_ref(root: Path) -> None:
    text = _read(handle_git_diff, root, ref="HEAD~2..HEAD", path="sub/a", args=["--stat"])
    assert "sub/a" in text
    assert "1 file changed" in text
    summary = json.loads(_read(handle_git_diff, root, ref="HEAD~1", path="b", format="summary"))
    assert [card["path"] for card in summary["files"]] == ["b"]
    assert "work b" in summary["diff_excerpt"]


@pytest.mark.parametrize("staged", [True, "true"])
def test_a_staged_diff_shows_the_index(root: Path, staged: object) -> None:
    Repo(root).index.add(["b"])
    text = _read(handle_git_diff, root, staged=staged)
    assert "work b" in text
    assert "work a" not in text
    assert "work b" not in _read(handle_git_diff, root, staged=False)


def test_a_commit_is_shown_for_one_file(root: Path) -> None:
    text = _read(handle_git_show, root, ref="HEAD", path="sub/a")
    assert "+second a" in text


def test_a_commit_without_the_file_says_how_to_read_it(root: Path) -> None:
    text = _read(handle_git_show, root, ref="HEAD", path="b")
    assert "HEAD shows no change of b" in text
    assert "ref 'HEAD:PATH'" in text


@pytest.mark.parametrize("read", [handle_git_diff, handle_git_log])
def test_a_path_without_a_result_is_said_to_have_none(read: Read, root: Path) -> None:
    assert "nothing for absent" in _read(read, root, path="absent")


def test_a_path_is_taken_from_the_folder_of_the_call(root: Path) -> None:
    assert "second a" in _read(handle_git_log, root, cwd="sub", path="a")


def test_the_history_of_a_deleted_file_can_be_read(root: Path) -> None:
    (root / "b").unlink()
    assert "only b" in _read(handle_git_log, root, path="b")


def test_a_path_is_not_a_pattern(root: Path) -> None:
    assert "nothing for *" in _read(handle_git_log, root, path="*")
    assert "nothing for :(top)b" in _read(handle_git_log, root, path=":(top)b")


@_ALL
@pytest.mark.parametrize("path", ["..", "../x", "/etc/passwd", "link/x", ["b", "../x"]])
def test_a_path_outside_the_allowed_roots_is_refused(read: Read, root: Path, path: object) -> None:
    (root / "link").symlink_to(root.parent)
    with pytest.raises(InvalidParamsError, match="outside the allowed roots"):
        _read(read, root, ref="HEAD", path=path)


@_ALL
@pytest.mark.parametrize(
    "ref", ["--output=x", "-O/etc/passwd", "--all", "-n 3", "HEAD\0", " --all", 5]
)
def test_a_ref_is_never_an_option(read: Read, root: Path, ref: object) -> None:
    with pytest.raises(InvalidParamsError, match="ref"):
        _read(read, root, ref=ref)
    assert not (root / "x").exists()


@pytest.mark.parametrize("args", [["--output=x"], ["--ext-diff"], ["--textconv"]])
def test_the_diff_safeguards_stay_with_a_path(root: Path, args: list[str]) -> None:
    with pytest.raises(InvalidParamsError):
        _read(handle_git_diff, root, path="b", ref="HEAD", args=args)


def test_a_path_that_is_no_text_is_refused(root: Path) -> None:
    with pytest.raises(InvalidParamsError, match="path"):
        _read(handle_git_log, root, path=[5])


def test_the_header_of_a_commit_has_no_file_part(root: Path) -> None:
    with pytest.raises(InvalidParamsError, match="format 'raw'"):
        _read(handle_git_show, root, ref="HEAD", path="b", format="summary")
