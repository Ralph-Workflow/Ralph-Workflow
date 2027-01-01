from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.git.git_file_list import GitFileList
from ralph.git.git_operation_error import GitOperationError
from ralph.language_detector import detect_languages, get_project_stack, project_files
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path


def _write(root: Path, name: str, text: str = "x = 1\n") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _git_lists(monkeypatch: pytest.MonkeyPatch, answers: dict[Path, tuple[str, ...]]) -> list[Path]:
    asked: list[Path] = []

    def _list(folder: Path, *, timeout_s: float | None = None) -> GitFileList:
        assert timeout_s is not None and timeout_s <= 10
        asked.append(folder)
        if folder not in answers:
            raise GitOperationError("ls-files", "not a git repository")
        return GitFileList(frozenset(answers[folder]), ())

    monkeypatch.setattr(project_files, "files_git_does_not_ignore", _list)
    return asked


def test_ignored_files_change_nothing_about_the_detected_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "src/app.py")
    _git_lists(monkeypatch, {tmp_path: ("src/app.py",)})
    before = get_project_stack(tmp_path)
    _write(tmp_path, "tmp/copy/package.json", '{"dependencies": {"react": "19"}}')
    _write(tmp_path, "tmp/copy/tests/app.test.ts")
    assert get_project_stack(tmp_path) == before
    assert before.primary_language == "Python"


def test_no_folder_is_opened_when_git_lists_the_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "src/app.py")
    _write(tmp_path, "tmp/copy/deep/other.rb")
    _git_lists(monkeypatch, {tmp_path: ("src/app.py",)})
    opened: list[str] = []

    def _noted(_self: FsWorkspace, path: str) -> list[str]:
        opened.append(path)
        return []

    monkeypatch.setattr(FsWorkspace, "list_dir", _noted)
    assert get_project_stack(tmp_path).primary_language == "Python"
    assert opened == []


def test_a_deleted_file_that_is_still_tracked_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "src/app.py")
    _git_lists(monkeypatch, {tmp_path: ("src/app.py", "tests/check.rb")})
    stack = get_project_stack(tmp_path)
    assert stack.secondary_languages == []
    assert not stack.has_tests


def test_a_repository_inside_the_project_counts_without_its_ignored_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("app.py", "engine/src/core.rs", "engine/out/made.go"):
        _write(tmp_path, name)
    _git_lists(monkeypatch, {tmp_path: ("app.py", "engine"), tmp_path / "engine": ("src/core.rs",)})
    assert detect_languages(tmp_path) == ["Python", "Rust"]


def test_git_is_asked_once_about_an_inner_repository_it_cannot_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("app.py", "engine/a/one.rs", "engine/b/two.rs"):
        _write(tmp_path, name)
    asked = _git_lists(monkeypatch, {tmp_path: ("app.py", "engine")})
    stack = get_project_stack(tmp_path)
    assert (stack.primary_language, stack.secondary_languages) == ("Python", [])
    assert asked == [tmp_path, tmp_path / "engine"]


def test_a_link_to_a_folder_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, "app.py")
    _write(tmp_path, "tmp/made/out.go")
    (tmp_path / "made").symlink_to("tmp/made", target_is_directory=True)
    _git_lists(monkeypatch, {tmp_path: ("app.py", "made")})
    assert detect_languages(tmp_path) == ["Python"]


@pytest.mark.parametrize("git_answers", [True, False])
def test_every_folder_is_read_when_git_lists_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, git_answers: bool
) -> None:
    _write(tmp_path, "src/app.py")
    _write(tmp_path, "tmp/other.rb")
    _git_lists(monkeypatch, {tmp_path: ()} if git_answers else {})
    assert detect_languages(tmp_path) == ["Python", "Ruby"]
