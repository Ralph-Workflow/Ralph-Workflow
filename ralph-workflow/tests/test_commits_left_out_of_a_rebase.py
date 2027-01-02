from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.git.rebase.commits_left_out import CommitsOfARebase, commits_left_out
from tests.test_a_rebase_git_had_only_begun_is_undone import _Begun

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]


class _Rebased(_Begun):
    monkeypatch: pytest.MonkeyPatch

    def own(self, name: str, text: str, message: str | None = None) -> str:
        (self.run / name).write_text(text, encoding="utf-8")
        self.git(self.run, "add", "-A")
        self.git(self.run, "commit", "-qm", message or f"own {name}")
        return self.git(self.run, "rev-parse", "HEAD")

    def theirs(self, name: str, text: str) -> None:
        (self.main / name).write_text(text, encoding="utf-8")
        self.git(self.main, "add", "-A")
        self.git(self.main, "commit", "-qm", f"theirs {name}")

    def rebase(self, *options: str) -> None:
        self.before = self.git(self.run, "rev-parse", "HEAD")
        self.git(self.run, "rebase", "-q", *options, "main")

    def left_out(self, *resolved_to_nothing: str) -> tuple[str, ...]:
        return commits_left_out(
            self.run,
            CommitsOfARebase(
                before=self.before,
                after=self.git(self.run, "rev-parse", "HEAD"),
                onto=self.git(self.main, "rev-parse", "main"),
                resolved_to_nothing=resolved_to_nothing,
            ),
        )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Rebased:
    rebased = _Rebased(tmp_path)
    rebased.monkeypatch = monkeypatch
    rebased.commit(rebased.main, "other.txt")
    return rebased


def test_a_whole_rebase_leaves_nothing_out(project: _Rebased) -> None:
    for name in ("a", "b"):
        project.own(name, name)
    project.rebase()

    assert project.left_out() == ()


@pytest.mark.parametrize("dropped", [0, 1, 2])
@pytest.mark.parametrize("same_message", [False, True])
def test_a_commit_that_did_not_come_along_is_named(
    project: _Rebased, dropped: int, same_message: bool
) -> None:
    message = "work in progress" if same_message else None
    own = [project.own(name, f"{name}\n", message) for name in ("a", "b", "c")]
    project.rebase()
    project.git(project.run, "reset", "-q", "--hard", "main")
    for index, commit in enumerate(own):
        if index != dropped:
            project.git(project.run, "cherry-pick", commit)

    assert len(project.left_out()) == 1
    if not same_message:
        assert project.left_out() == (own[dropped],)


def test_a_change_the_target_already_has_counts(project: _Rebased) -> None:
    project.own("same", "the same\n")
    project.own("later", "later\n")
    project.theirs("same", "the same\n")
    project.theirs("same", "changed afterwards\n")
    project.rebase()

    assert project.left_out() == ()


def test_a_change_git_found_empty_at_its_place_counts(project: _Rebased) -> None:
    project.own("list", "one\n")
    project.own("list", "one\ntwo\n")
    project.theirs("list", "one\n")
    project.theirs("more", "more\n")
    project.rebase()
    project.own("list", "something else\n")

    assert project.left_out() == ()


def test_a_reworded_commit_counts(project: _Rebased) -> None:
    project.own("a", "a\n")
    project.rebase()
    project.git(project.run, "commit", "-q", "--amend", "-m", "a better message")

    assert project.left_out() == ()


def test_a_resolved_conflict_counts(project: _Rebased) -> None:
    project.own("list", "ours\n")
    project.theirs("list", "theirs\n")
    project.before = project.git(project.run, "rev-parse", "HEAD")
    project.stopped("rebase", "main")
    (project.run / "list").write_text("both\n", encoding="utf-8")
    project.git(project.run, "add", "list")
    project.git(project.run, "-c", "core.editor=true", "rebase", "--continue")

    assert project.left_out() == ()


def test_a_conflict_resolved_to_nothing_counts_only_when_it_was_noted(project: _Rebased) -> None:
    own = project.own("list", "ours\n")
    project.theirs("list", "theirs\n")
    project.before = own
    project.stopped("rebase", "main")
    project.git(project.run, "rebase", "--skip")

    assert project.left_out() == (own,)
    assert project.left_out(own) == ()


@pytest.mark.parametrize("lost", [False, True])
def test_equal_commits_are_counted_and_not_looked_up(project: _Rebased, lost: bool) -> None:
    for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        project.monkeypatch.setenv(name, "2026-01-01T00:00:00Z")
    project.own("list", "one\n", "wip")
    second = project.own("list", "one\ntwo\n", "wip")
    project.theirs("more", "more\n")
    project.rebase()
    if lost:
        project.git(project.run, "reset", "-q", "--hard", "HEAD~1")

    assert project.left_out() == ((second,) if lost else ())


def test_merges_and_empty_commits_from_before_the_rebase_count(project: _Rebased) -> None:
    project.own("first", "first\n")
    project.git(project.run, "merge", "-q", "--no-edit", "main")
    project.git(project.run, "switch", "-qc", "side")
    project.own("side", "side\n")
    project.git(project.run, "switch", "-q", "work")
    project.own("second", "second\n")
    project.git(project.run, "merge", "-q", "--no-edit", "side")
    project.git(project.run, "commit", "-q", "--allow-empty", "-m", "nothing in it")
    project.theirs("more", "more\n")
    project.rebase()

    assert project.left_out() == ()
    project.git(project.run, "rebase", "-q", "--no-keep-empty", "--force-rebase", "main")
    assert project.left_out() == ()


def test_commits_combined_into_one_count(project: _Rebased) -> None:
    for text in ("one\n", "one\ntwo\n", "one\ntwo\nthree\n"):
        project.own("list", text)
    project.own("apart", "apart\n")
    project.theirs("more", "more\n")
    project.rebase()
    project.git(project.run, "reset", "-q", "--soft", "main")
    project.git(project.run, "commit", "-qm", "all of it", "--date=2020-01-01T00:00:00Z")

    assert project.left_out() == ()
