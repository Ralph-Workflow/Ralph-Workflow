from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, TypedDict

import pytest

from ralph.git.git_file_list import (
    GitFileList,
    files_git_does_not_ignore,
    git_ignores_folder,
)
from ralph.git.git_operation_error import GitOperationError
from ralph.mcp.tools.workspace import (
    WORKSPACE_READ_CAPABILITY,
    handle_grep_files,
    handle_search_files,
    searchable_files,
)
from ralph.workspace.fs import FsWorkspace
from tests._non_ascii_filename import write_non_ascii_file
from tests.mock_session import MockSession
from tests.test_pending_merge_commit_recovery import _git

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_repositories_inside_the_project_are_searched_by_their_own_rules": (
        "Exercise non-ASCII paths even on filesystems that reject invalid UTF-8 bytes."
    ),
}

_COPY = ".agent/scratch/seed/tests/test_a.py"
_LEFT_OUT = "Files excluded by .gitignore were not searched."


class _Found(TypedDict, total=False):
    matches: list[str]
    truncated: bool
    ignored_note: str


def _write(root: Path, *paths: str) -> None:
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("a = 1\n", encoding="utf-8")


def _search(root: Path, **params: object) -> _Found:
    result = handle_search_files(
        MockSession(WORKSPACE_READ_CAPABILITY),
        FsWorkspace(root),
        {"pattern": "test_*.py", **params},
    )
    found: _Found = json.loads(result.content[0].text)
    return found


def _git_lists(
    monkeypatch: pytest.MonkeyPatch, root: Path, *entries: str, fails: str = ""
) -> list[Path]:
    (root / ".git").mkdir()
    asked: list[Path] = []

    def _list(folder: Path, *, timeout_s: float | None = None) -> GitFileList:
        assert timeout_s is not None and timeout_s <= 2
        asked.append(folder)
        if fails:
            raise GitOperationError("ls-files", fails)
        return GitFileList(frozenset(entries), ())

    monkeypatch.setattr(searchable_files, "git_ignores_folder", lambda _folder, **_limit: False)
    monkeypatch.setattr(searchable_files, "files_git_does_not_ignore", _list)
    return asked


def test_copies_in_an_ignored_folder_do_not_push_out_the_real_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, _COPY, "tests/test_a.py", "tests/test_b.py")
    _git_lists(monkeypatch, tmp_path, "tests/test_a.py", "tests/test_b.py")

    found = _search(tmp_path, limit=2)

    assert found["matches"] == ["tests/test_a.py", "tests/test_b.py"]
    assert found["truncated"] is False
    assert "ignored_note" not in found


def test_ignored_folders_are_not_even_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, _COPY, "tests/test_a.py")
    _git_lists(monkeypatch, tmp_path, "tests/test_a.py")
    opened: list[str] = []
    monkeypatch.setattr(FsWorkspace, "walk_files", lambda _self, base: opened.append(base))

    assert _search(tmp_path)["matches"] == ["tests/test_a.py"]
    assert opened == []


def test_an_empty_answer_says_what_was_not_searched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, _COPY, "app.py")
    _git_lists(monkeypatch, tmp_path, "app.py")

    found = _search(tmp_path)

    assert found["matches"] == []
    assert found["ignored_note"].startswith(_LEFT_OUT)
    assert "include_ignored=true" in found["ignored_note"]


def test_an_answer_that_a_filter_empties_says_so_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, _COPY, "app.py")
    _git_lists(monkeypatch, tmp_path, "app.py")

    found = _search(tmp_path, pattern="*.py", role="test")

    assert found["matches"] == []
    assert found["ignored_note"].startswith(_LEFT_OUT)


def test_include_ignored_lists_them_without_asking_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, _COPY, "tests/test_a.py")
    asked = _git_lists(monkeypatch, tmp_path, "tests/test_a.py")

    found = _search(tmp_path, include_ignored=True)

    assert found["matches"] == [_COPY, "tests/test_a.py"]
    assert "ignored_note" not in found
    assert asked == []


def test_every_match_is_listed_when_git_fails_or_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, _COPY, "tests/test_a.py")
    _git_lists(monkeypatch, tmp_path, fails="timed out after 2 s")

    found = _search(tmp_path)

    assert found["matches"] == [_COPY, "tests/test_a.py"]
    assert found["ignored_note"] == (
        "Files excluded by .gitignore may be listed: Git ls-files failed: timed out after 2 s"
    )


def test_a_folder_without_git_is_searched_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, _COPY, "tests/test_a.py")
    asked = _git_lists(monkeypatch, tmp_path)
    (tmp_path / ".git").rmdir()

    found = _search(tmp_path)

    assert found["matches"] == [_COPY, "tests/test_a.py"]
    assert "ignored_note" not in found
    assert asked == []


def test_only_files_that_a_walk_would_find_are_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, outside = tmp_path / "project", tmp_path / "outside"
    _write(outside, "test_secret.py")
    _write(root, "tests/test_a.py", "build/test_built.py", "x/node_modules/test_dep.py")
    (root / "test_link.py").symlink_to("tests/test_a.py")
    (root / "test_out.py").symlink_to(outside / "test_secret.py")
    (root / "test_folder.py").symlink_to("tests")
    (root / "test_dangling.py").symlink_to("tests/test_never.py")
    walked = _search(root, include_ignored=True)["matches"]
    _git_lists(
        monkeypatch,
        root,
        "tests/test_a.py",
        "tests/test_deleted.py",
        "build/test_built.py",
        "x/node_modules/test_dep.py",
        "test_link.py",
        "test_out.py",
        "test_folder.py",
        "test_dangling.py",
    )

    assert _search(root)["matches"] == walked
    assert walked == ["test_dangling.py", "test_link.py", "tests/test_a.py"]


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_git_decides_what_is_ignored(tmp_git_repo: Path) -> None:
    (tmp_git_repo / ".gitignore").write_text(
        ".agent/\n*_gen.py\nout/\n*_kept.py\n!sub/test_again_gen.py\n", encoding="utf-8"
    )
    shown = [
        "nested/test_mine.py",
        "sub/test_again_gen.py",
        "tests/out/test_kept.py",
        "tests/test_kept.py",
        "tests/test_line\nbreak.py",
        "tests/test_untracked.py",
        "ü/test_ü.py",
    ]
    hidden = [
        _COPY,
        "nested/test_own.py",
        "out/test_loose.py",
        "tests/out/test_more.py",
        "tests/test_gen.py",
    ]
    _write(tmp_git_repo, *shown, *hidden, "tests/test_gone.py")
    (tmp_git_repo / "logs").mkdir()
    (tmp_git_repo / "nested/.gitignore").write_text("test_own.py\n", encoding="utf-8")
    _git(tmp_git_repo, "add", "-f", "tests/test_kept.py", "tests/out/test_kept.py")
    _git(tmp_git_repo, "add", "tests/test_gone.py")
    (tmp_git_repo / "tests/test_gone.py").unlink()

    assert _search(tmp_git_repo)["matches"] == shown
    assert _search(tmp_git_repo, include_ignored=True)["matches"] == sorted([*shown, *hidden])
    assert _search(tmp_git_repo, path="nested")["matches"] == ["nested/test_mine.py"]
    assert _search(tmp_git_repo, path=".agent/scratch/seed")["matches"] == [_COPY]
    assert _search(tmp_git_repo, path="out")["matches"] == ["out/test_loose.py"]
    assert _search(tmp_git_repo, path="tests/out")["matches"] == [
        "tests/out/test_kept.py",
        "tests/out/test_more.py",
    ]
    assert _search(tmp_git_repo / "nested")["matches"] == ["test_mine.py"]
    assert _search(tmp_git_repo / ".agent/scratch")["matches"] == ["seed/tests/test_a.py"]
    assert "ignored_note" in _search(tmp_git_repo, path="logs")


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_tracked_folder_that_became_a_link_is_not_searched_through_it(
    tmp_git_repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    _write(outside, "deep/test_secret.py")
    _write(tmp_git_repo, "data/deep/test_secret.py", "in/test_c.py", "real/test_c.py")
    _git(tmp_git_repo, "add", "data", "in", "real")
    for name, target in (("data", outside), ("in", "real")):
        (tmp_git_repo / name).rename(tmp_git_repo / f"{name}.old")
        (tmp_git_repo / name).symlink_to(target)
    (tmp_git_repo / ".gitignore").write_text("*.old/\n", encoding="utf-8")

    assert _search(tmp_git_repo)["matches"] == ["real/test_c.py"]
    assert _search(tmp_git_repo, path="in")["matches"] == ["in/test_c.py"]

    searched = handle_grep_files(
        MockSession(WORKSPACE_READ_CAPABILITY),
        FsWorkspace(tmp_git_repo),
        {"pattern": "a = 1"},
        find_rg=lambda: None,
    )
    assert "real/test_c.py" in searched.content[0].text
    assert "test_secret" not in searched.content[0].text


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_folder_that_no_search_enters_has_no_note(tmp_git_repo: Path) -> None:
    assert "ignored_note" not in _search(tmp_git_repo, path=".git")


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_repositories_inside_the_project_are_searched_by_their_own_rules(
    tmp_git_repo: Path,
) -> None:
    inner = tmp_git_repo / "inner"
    _write(tmp_git_repo, "inner/test_in.py", "inner/skipped/test_no.py")
    (inner / ".gitignore").write_text("skipped/\n", encoding="utf-8")
    _write(tmp_git_repo, "build/test_built.py")
    _git(inner, "init", "--quiet")
    _git(tmp_git_repo / "build", "init", "--quiet")
    name = write_non_ascii_file(tmp_git_repo, b"test_\xff.py", "").name

    assert _search(tmp_git_repo)["matches"] == ["inner/test_in.py", name]


def test_other_file_systems_are_left_out_as_in_a_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "test_a.py", "test_mounted.py", "disk/test_b.py", "repo/test_c.py")
    _git_lists(
        monkeypatch, tmp_path, "test_a.py", "test_mounted.py", "disk/test_b.py", "repo", "test_c.py"
    )
    own = tmp_path.stat().st_dev

    def _stat(path: Path) -> SimpleNamespace:
        elsewhere = path.name in {"test_mounted.py", "disk", "test_b.py", "repo"}
        return SimpleNamespace(st_mode=path.stat().st_mode, st_dev=own + elsewhere)

    monkeypatch.setattr(searchable_files, "DEFAULT_FILE_BACKEND", SimpleNamespace(stat=_stat))

    assert _search(tmp_path)["matches"] == ["test_a.py", "test_mounted.py"]


def test_a_repository_inside_that_git_cannot_read_is_walked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "inner/test_in.py", "test_a.py")
    (tmp_path / ".git").mkdir()

    def _list(folder: Path, *, timeout_s: float) -> GitFileList:
        if folder.name == "inner":
            raise GitOperationError("ls-files", f"not within {timeout_s}")
        return GitFileList(frozenset({"inner", "test_a.py"}), ())

    monkeypatch.setattr(searchable_files, "git_ignores_folder", lambda _folder, **_limit: False)
    monkeypatch.setattr(searchable_files, "files_git_does_not_ignore", _list)

    assert _search(tmp_path)["matches"] == ["inner/test_in.py", "test_a.py"]


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_damaged_index_is_named_and_everything_is_listed(tmp_git_repo: Path) -> None:
    _write(tmp_git_repo, "test_a.py")
    (tmp_git_repo / ".git/index").write_bytes(b"damaged")

    found = _search(tmp_git_repo)

    assert found["matches"] == ["test_a.py"]
    assert found["ignored_note"].startswith("Files excluded by .gitignore may be listed: ")
    assert "index" in found["ignored_note"]


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
@pytest.mark.parametrize("question", [files_git_does_not_ignore, git_ignores_folder])
def test_a_question_to_git_ends_at_its_limit(
    tmp_git_repo: Path, question: Callable[..., object]
) -> None:
    with pytest.raises(GitOperationError, match="timed out"):
        question(tmp_git_repo, timeout_s=-1)
