from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from ralph.git.operations import GitOperationError, find_repo_root

_MANY = 148


def _git_dir(git: Path) -> None:
    (git / "objects").mkdir(parents=True)
    (git / "refs").mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n")


def _add_worktree(main: Path, folder: Path, name: str, written: str | None = None) -> Path:
    entry = main / ".git" / "worktrees" / name
    entry.mkdir(parents=True)
    (entry / "HEAD").write_text("ref: refs/heads/main\n")
    (entry / "commondir").write_text("../..\n")
    (entry / "gitdir").write_text(f"{folder / '.git' if written is None else written}\n")
    folder.mkdir(parents=True)
    (folder / ".git").write_text(f"gitdir: {entry}\n")
    return folder


def _lose(worktree: Path) -> Path:
    (worktree / ".git").unlink()
    return worktree


def _assert_lost(folder: Path, worktree: Path, top: Path) -> None:
    with pytest.raises(GitOperationError, match=re.escape(f"{worktree} is a worktree of {top},")):
        find_repo_root(folder)


@pytest.fixture
def main(tmp_path: Path) -> Path:
    main = tmp_path.resolve() / "main"
    _git_dir(main / ".git")
    return main


@pytest.fixture
def many(main: Path) -> Path:
    for number in range(_MANY):
        _add_worktree(main, main.parent / "others" / str(number), f"other{number}")
    return main


def _subfolder(top: Path) -> Path:
    folder = top / "packages" / "app"
    folder.mkdir(parents=True)
    return folder


def test_a_subfolder_belongs_to_a_repository_without_worktrees(main: Path) -> None:
    assert find_repo_root(_subfolder(main)) == main


def test_a_subfolder_of_the_main_checkout_belongs_to_it(many: Path) -> None:
    assert find_repo_root(_subfolder(many)) == many


def test_a_subfolder_of_a_linked_worktree_belongs_to_it(many: Path) -> None:
    linked = _add_worktree(many, many / "wt-linked", "linked")

    assert find_repo_root(_subfolder(linked)) == linked


@pytest.mark.parametrize("below", ["", "packages/app"])
def test_a_lost_worktree_is_found_among_many(many: Path, below: str) -> None:
    lost = _lose(_add_worktree(many, many / "wt-lost", "lost"))
    (lost / below).mkdir(parents=True, exist_ok=True)

    _assert_lost(lost / below, lost, many)


def test_a_lost_worktree_inside_a_linked_worktree_is_found(many: Path) -> None:
    linked = _add_worktree(many, many.parent / "wt-linked", "linked")
    lost = _lose(_add_worktree(many, linked / "wt-lost", "lost"))

    _assert_lost(lost, lost, linked)


def test_a_lost_worktree_is_found_through_a_link_to_the_folder(many: Path) -> None:
    lost = _lose(_add_worktree(many, many / "wt-lost", "lost"))
    link = many.parent / "link"
    link.symlink_to(lost)

    _assert_lost(link, lost, many)


def test_a_lost_worktree_is_found_when_git_wrote_the_path_through_a_link(many: Path) -> None:
    link = many.parent / "link"
    link.symlink_to(many)
    lost = _lose(_add_worktree(many, many / "wt-lost", "lost", str(link / "wt-lost" / ".git")))

    _assert_lost(lost, lost, many)


def test_a_lost_worktree_is_found_when_git_wrote_a_relative_path(many: Path) -> None:
    lost = _lose(_add_worktree(many, many / "wt-lost", "lost", "../../../wt-lost/.git"))

    _assert_lost(lost, lost, many)


@pytest.mark.parametrize("below", ["", "packages/app"])
@pytest.mark.parametrize(
    "written", ["{main}/gone/../wt-lost/.git", "../../../gone/../wt-lost/.git"]
)
def test_a_lost_worktree_is_found_when_its_path_leads_through_a_deleted_folder(
    many: Path, written: str, below: str
) -> None:
    lost = _lose(_add_worktree(many, many / "wt-lost", "lost", written.format(main=many)))
    (lost / below).mkdir(parents=True, exist_ok=True)

    _assert_lost(lost / below, lost, many)


def test_worktrees_whose_folders_are_gone_change_nothing(many: Path) -> None:
    gone = _add_worktree(many, many / "wt-gone", "gone")
    shutil.rmtree(gone)
    shutil.rmtree(many.parent / "others")

    assert find_repo_root(_subfolder(many)) == many
    _assert_lost(gone, gone, many)


def test_an_entry_without_a_path_is_left_out(many: Path) -> None:
    (many / ".git" / "worktrees" / "other0" / "gitdir").unlink()
    lost = _lose(_add_worktree(many, many / "wt-lost", "lost"))

    assert find_repo_root(_subfolder(many)) == many
    _assert_lost(lost, lost, many)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
def test_an_entry_that_cannot_be_read_is_an_error(many: Path) -> None:
    (many / ".git" / "worktrees" / "other0" / "gitdir").chmod(0)

    with pytest.raises(PermissionError):
        find_repo_root(_subfolder(many))


def test_more_worktrees_do_not_resolve_more_paths(
    many: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolved: list[Path] = []
    resolve = Path.resolve

    def note(path: Path, strict: bool = False) -> Path:
        resolved.append(path)
        return resolve(path, strict)

    folder = _subfolder(many)
    monkeypatch.setattr(Path, "resolve", note)

    assert find_repo_root(folder) == many
    assert len(resolved) < _MANY / 10
