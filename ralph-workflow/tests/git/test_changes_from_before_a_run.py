from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from ralph.git.changes_before_run import (
    UncommittedChanges,
    forget_committed_changes,
    remember_changes_before_run,
    uncommitted_changes,
)
from ralph.mcp.artifacts.file_backend import PathFileBackend
from tests._scenario_git import commit_file, git

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]


def test_a_change_counts_as_earlier_as_long_as_its_content_stays(tmp_git_repo: Path) -> None:
    for name in ("edited.txt", "deleted.txt"):
        commit_file(tmp_git_repo, name, "base\n", f"docs: {name}")
    (tmp_git_repo / "edited.txt").write_text("mine\n", encoding="utf-8")
    (tmp_git_repo / "deleted.txt").unlink()
    (tmp_git_repo / "link").symlink_to("edited.txt")
    remember_changes_before_run(tmp_git_repo)
    (tmp_git_repo / "edited.txt").unlink()
    (tmp_git_repo / "edited.txt").write_text("mine\n", encoding="utf-8")
    os.utime(tmp_git_repo / "edited.txt", (1, 1))

    assert uncommitted_changes(tmp_git_repo) == UncommittedChanges(
        (), ("deleted.txt", "edited.txt", "link")
    )

    (tmp_git_repo / "link").unlink()
    (tmp_git_repo / "link").symlink_to("deleted.txt")

    assert uncommitted_changes(tmp_git_repo).of_this_run == ("link",)


def test_state_of_ralph_and_repositories_inside_are_no_changes(tmp_git_repo: Path) -> None:
    (tmp_git_repo / ".agent").mkdir(exist_ok=True)
    (tmp_git_repo / ".agent" / "note.md").write_text("x\n", encoding="utf-8")
    git(tmp_git_repo, "add", "--force", ".agent/note.md")
    inner = tmp_git_repo / "inner"
    inner.mkdir()
    git(inner, "init", "-q")
    commit_file(inner, "a.txt", "a\n", "docs: a")

    assert uncommitted_changes(tmp_git_repo) == UncommittedChanges((), ())


def test_changes_that_cannot_be_listed_are_an_error(tmp_git_repo: Path) -> None:
    (tmp_git_repo / ".git" / "index").write_text("damaged\n", encoding="utf-8")

    with pytest.raises(OSError, match="could not be listed"):
        uncommitted_changes(tmp_git_repo)


def test_a_folder_without_git_has_nothing_to_remember(tmp_path: Path) -> None:
    remember_changes_before_run(tmp_path)

    assert list(tmp_path.iterdir()) == []


def test_a_new_run_forgets_the_changes_of_the_last_one(tmp_git_repo: Path) -> None:
    (tmp_git_repo / "old.txt").write_text("x\n", encoding="utf-8")
    remember_changes_before_run(tmp_git_repo)
    (tmp_git_repo / "old.txt").unlink()
    remember_changes_before_run(tmp_git_repo)
    (tmp_git_repo / "old.txt").write_text("x\n", encoding="utf-8")

    assert uncommitted_changes(tmp_git_repo).of_this_run == ("old.txt",)


def test_a_file_made_executable_by_the_run_is_a_change_of_the_run(tmp_git_repo: Path) -> None:
    script = tmp_git_repo / "script.sh"
    script.write_text("true\n", encoding="utf-8")
    remember_changes_before_run(tmp_git_repo)
    script.chmod(script.stat().st_mode | 0o111)

    assert uncommitted_changes(tmp_git_repo).of_this_run == ("script.sh",)


def test_very_many_bytes_are_remembered_without_reading_them(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(9):
        with (tmp_git_repo / f"large-{number}.bin").open("wb") as large:
            large.truncate(8 * 1024 * 1024)

    read: list[str] = []

    def note(_backend: object, path: Path) -> bytes:
        read.append(path.name)
        return path.open("rb").read()

    with monkeypatch.context() as patched:
        patched.setattr(PathFileBackend, "read_bytes", note)
        remember_changes_before_run(tmp_git_repo)

    assert not any(name.startswith("large-") for name in read)
    assert len(uncommitted_changes(tmp_git_repo).from_before) == 9


def test_a_committed_change_is_named_once_and_no_longer_counts_as_earlier(
    tmp_git_repo: Path,
) -> None:
    for name in ("committed.txt", "deleted.txt", "changed.txt", "open.txt"):
        commit_file(tmp_git_repo, name, "base\n", f"docs: {name}")
    for name in ("committed.txt", "changed.txt", "open.txt"):
        (tmp_git_repo / name).write_text("mine\n", encoding="utf-8")
    (tmp_git_repo / "deleted.txt").unlink()
    remember_changes_before_run(tmp_git_repo)
    (tmp_git_repo / "changed.txt").write_text("of an agent\n", encoding="utf-8")
    git(tmp_git_repo, "add", "--", "committed.txt", "deleted.txt", "changed.txt")
    git(tmp_git_repo, "commit", "-q", "-m", "docs: before the run")

    assert forget_committed_changes(tmp_git_repo) == ("committed.txt", "deleted.txt")
    assert forget_committed_changes(tmp_git_repo) == ()
    assert uncommitted_changes(tmp_git_repo).from_before == ("open.txt",)

    git(tmp_git_repo, "revert", "--no-edit", "HEAD")
    (tmp_git_repo / "deleted.txt").unlink()

    assert uncommitted_changes(tmp_git_repo).of_this_run == ("deleted.txt",)
