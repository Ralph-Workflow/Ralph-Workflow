from __future__ import annotations

import os
import subprocess
import time
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.git.rebase.rebase_continuation import RebaseContinuationError, continue_rebase_at
from ralph.pipeline.auto_integrate_ff import fast_forward_target
from ralph.pipeline.auto_integrate_record import IntegrationRecord, write_record
from ralph.pipeline.auto_integrate_recovery_terminal import delete_rebase_backup_refs
from ralph.pipeline.resolution_outcome import ResolvedOutcome
from tests.test_a_rebase_git_had_only_begun_is_undone import _KILL_GIT, _Begun

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from ralph.pipeline.conflict_resolution import RebaseStop

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]

_OWN = ("one", "two", "three")
_MOMENTS = ("writing", "prepared", "committed")


class _Picked(_Begun):
    def three_commits(self) -> None:
        self.commit(self.main, "other.txt")
        for name in _OWN:
            (self.run / f"{name}.txt").write_text(f"{name}\n", encoding="utf-8")
            with (self.run / "list.txt").open("a", encoding="utf-8") as shared:
                shared.write(f"{name}\n")
            self.git(self.run, "add", "-A")
            self.git(self.run, "commit", "-qm", f"own {name}")
        self.begun_at = self.git(self.run, "rev-parse", "HEAD")

    def killed_at(self, name: str, moment: str) -> None:
        if moment == "writing":
            self.killed_while_writing(f"{name}.txt")
            return
        hooks = self.main.parent / "hooks"
        hooks.mkdir()
        hook = hooks / "reference-transaction"
        done = self.git_dir() / "rebase-merge/done"
        hook.write_text(
            f'#!/bin/sh\n[ "$1" = {moment} ] && grep -q " HEAD$" && tail -n 1 "{done}" '
            f'| grep -q "own {name}$" && {_KILL_GIT}\nexit 0\n',
            encoding="utf-8",
        )
        hook.chmod(0o755)
        self.stopped("-c", f"core.hooksPath={hooks}", "rebase", "main")
        self.killed_long_ago()

    def killed_at_change(self, number: int) -> None:
        hooks, count = self.main.parent / "hooks", self.main.parent / "count"
        hooks.mkdir()
        hook = hooks / "reference-transaction"
        hook.write_text(
            f'#!/bin/sh\necho >> "{count}"\n[ $(wc -l < "{count}") = {number} ] && {_KILL_GIT}\n'
            "exit 0\n",
            encoding="utf-8",
        )
        hook.chmod(0o755)
        self.stopped("-c", f"core.hooksPath={hooks}", "rebase", "main")
        self.killed_long_ago()

    def about_to_continue(self) -> None:
        write_record(
            self.run,
            IntegrationRecord(
                phase="integrating",
                target="main",
                pre_feature_sha=self.begun_at,
                pre_target_sha=self.git(self.main, "rev-parse", "main"),
                feature_branch="work",
                resolving_rebase=True,
                rebase_continue_pending=True,
                rebase_continue_head=self.git(self.run, "rev-parse", "HEAD"),
                rebase_continue_stop=self.git(self.run, "rev-parse", "REBASE_HEAD"),
                rebase_continue_tree=self.git(self.run, "write-tree"),
            ),
        )

    def killed_in_the_commit_of_a_continuation(self, name: str) -> None:
        hooks = self.main.parent / "hooks"
        hooks.mkdir()
        hook = hooks / name
        moved = '[ "$1" = committed ] && grep -q " HEAD$"' if name != "post-commit" else "true"
        hook.write_text(
            f"#!/bin/sh\n{moved} && kill -9 $(ps -o ppid= -p $PPID) $PPID\nexit 0\n",
            encoding="utf-8",
        )
        hook.chmod(0o755)
        self.stopped(
            "-c", f"core.hooksPath={hooks}", "-c", "core.editor=true", "rebase", "--continue"
        )
        self.killed_long_ago()

    def killed_long_ago(self) -> None:
        past = time.time() - 3600
        for lock in (self.main / ".git").rglob("*.lock"):
            os.utime(lock, (past, past))

    def subjects(self, commits: str) -> list[str]:
        return self.git(self.run, "log", "--reverse", "--format=%s", commits).splitlines()

    def named(self, commit: str) -> list[str]:
        wanted = ("--reverse", f"-{len(_OWN) + 2}", "--format=%an %ae %at %B%x01")
        return self.git(self.run, "log", *wanted, commit).split("\x01")


@pytest.fixture
def project(tmp_path: Path) -> _Picked:
    picked = _Picked(tmp_path)
    picked.three_commits()
    return picked


@pytest.fixture
def warned() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="WARNING")
    yield lines
    logger.remove(sink)


@pytest.mark.parametrize("name", _OWN)
@pytest.mark.parametrize("moment", _MOMENTS)
def test_every_commit_lands_wherever_git_was_killed(
    project: _Picked, name: str, moment: str
) -> None:
    before = project.git(project.run, "rev-parse", "main")
    project.killed_at(name, moment)
    assert project.has("rebase-merge")
    project.recorded_as_ralphs(project.begun_at)

    told = [project.recover(), project.plan()]

    landed = project.landed()
    assert project.subjects(f"{before}..{landed}") == [f"own {own}" for own in _OWN], told
    assert project.git(project.run, "show", f"{landed}:list.txt").split() == list(_OWN)
    assert not project.has("rebase-merge")
    assert project.status().replace("?? .agent/", "") == ""


@pytest.mark.parametrize("moment", ["writing", "prepared"])
def test_git_never_goes_on_without_the_commit_it_was_applying(
    project: _Picked, moment: str
) -> None:
    project.killed_at("two", moment)
    project.unlocked()
    found = project.status()

    with pytest.raises(RebaseContinuationError, match="own two"):
        continue_rebase_at(project.run)

    assert project.has("rebase-merge")
    assert project.status() == found
    subprocess.run(["git", "rebase", "--abort"], cwd=project.run, check=True, capture_output=True)
    assert project.subjects("main..work") == [f"own {own}" for own in _OWN]


@pytest.mark.parametrize("number", range(1, 24))
def test_a_kill_at_any_change_of_a_reference_ends_in_a_whole_landing(
    tmp_path: Path, number: int
) -> None:
    project = _Picked(tmp_path)
    project.both_sides()
    before = project.git(project.run, "rev-parse", "main")
    own = project.subjects("main..work")
    project.killed_at_change(number)
    assert project.has("rebase-merge")
    project.recorded_as_ralphs(project.begun_at)

    told = [project.recover(), project.plan()]

    landed = project.landed()
    assert project.subjects(f"{before}..{landed}") == own, told
    assert project.git(project.run, "rev-parse", "--abbrev-ref", "HEAD") == "work"
    assert landed == project.git(project.run, "rev-parse", "work")
    assert (project.run / "own.txt").exists()
    assert not project.has("rebase-merge")
    assert not project.locks()


def _hide_the_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in ("git.rebase.rebase_continuation", "pipeline._half_started_rebase_recovery"):
        monkeypatch.setattr(f"ralph.{module}.unapplied_pick", lambda _root: None)


def test_a_rebase_that_lost_a_commit_for_any_other_reason_never_lands(
    project: _Picked, monkeypatch: pytest.MonkeyPatch, warned: list[str]
) -> None:
    lost = project.git(project.run, "rev-parse", "work")
    target = project.git(project.run, "rev-parse", "main")
    project.killed_while_writing("three.txt")
    project.unlocked()
    project.git(project.run, "reset", "-q", "--hard", "HEAD")
    project.recorded_as_ralphs(project.begun_at)
    _hide_the_cause(monkeypatch)

    for _ in range(4):
        project.recover()
        outcome = project.plan()

    assert project.landed() == target
    assert outcome is not None
    assert f"`git cherry-pick {lost}`" in (outcome.last_reason or "")
    assert len([line for line in warned if "left out" in line]) == 1

    project.git(project.run, "cherry-pick", lost)
    project.recover()
    project.plan()

    landed = project.landed()
    assert sorted(project.subjects(f"{target}..{landed}")) == sorted(f"own {o}" for o in _OWN)


@pytest.mark.parametrize("lost", [False, True])
def test_the_last_copy_of_a_commit_outlives_the_backup(project: _Picked, lost: bool) -> None:
    backup = f"refs/rebase-backup/12345678-{project.begun_at[:8]}-{project.begun_at}"
    project.git(project.run, "update-ref", backup, project.begun_at)
    project.git(project.run, "rebase", "-q", "main")
    if lost:
        project.git(project.run, "reset", "-q", "--hard", "HEAD~1")

    delete_rebase_backup_refs(project.run, backup)

    refs = project.git(project.run, "for-each-ref", "--format=%(refname)", "refs/rebase-backup/")
    assert refs == ""
    kept = [project.git(project.run, "rev-parse", ref) for ref in project.kept()]
    assert kept == ([project.begun_at] if lost else [])


def _ours(side: str) -> Callable[..., bool]:
    def resolver(root: Path, _target: str, stop: RebaseStop) -> bool:
        for path in stop.conflicted_files:
            text = {"main": "theirs\n", "both": "theirs\nours\n"}[side]
            (root / path).write_text(text, encoding="utf-8")
        return True

    return resolver


def _a_conflict(project: _Picked) -> None:
    for folder, text in ((project.main, "theirs\n"), (project.run, "ours\n")):
        (folder / "list").write_text(text, encoding="utf-8")
        project.git(folder, "add", "-A")
        project.git(folder, "commit", "-qm", f"the list is {text.strip()}")
    project.begun_at = project.git(project.run, "rev-parse", "HEAD")


def _complaints(warned: list[str]) -> list[str]:
    return [line for line in warned if "left out" in line or "not in the branch" in line]


@pytest.mark.parametrize("side", ["main", "both"])
def test_a_resolved_conflict_lands_without_a_complaint(
    project: _Picked, warned: list[str], side: str
) -> None:
    _a_conflict(project)

    for _ in range(3):
        outcome = project.plan(_ours(side))

    landed = project.landed()
    assert landed == project.git(project.run, "rev-parse", "work"), outcome
    assert project.git(project.run, "show", f"{landed}:list").split()[0] == "theirs"
    assert {f"own {own}" for own in _OWN} <= set(project.subjects(landed))
    assert not _complaints(warned)


@pytest.mark.parametrize("number", range(1, 46, 2))
def test_a_kill_around_a_conflicting_commit_loses_nothing(
    project: _Picked, warned: list[str], number: int
) -> None:
    _a_conflict(project)
    project.killed_at_change(number)
    project.recorded_as_ralphs(project.begun_at)

    for _ in range(3):
        project.recover()
        outcome = project.plan(_ours("both"))

    landed = project.landed()
    assert project.git(project.run, "show", f"{landed}:list").split() == ["theirs", "ours"], outcome
    assert {"the list is ours", *(f"own {own}" for own in _OWN)} <= set(project.subjects(landed))
    assert not project.has("rebase-merge")
    assert not _complaints(warned)


@pytest.mark.parametrize("later", [False, True])
@pytest.mark.parametrize("hook", ["reference-transaction", "post-commit"])
def test_a_kill_right_after_a_resolved_commit_was_made_lands_it_once(
    project: _Picked, warned: list[str], hook: str, later: bool
) -> None:
    _a_conflict(project)
    if later:
        project.commit(project.run, "last.txt")
        project.begun_at = project.git(project.run, "rev-parse", "HEAD")
    target = project.git(project.run, "rev-parse", "main")
    own = project.subjects("main..work")
    project.stopped("rebase", "main")
    (project.run / "list").write_text("theirs\nours\n", encoding="utf-8")
    project.git(project.run, "add", "list")
    project.about_to_continue()
    stopped_at = project.git(project.run, "rev-parse", "HEAD")
    project.killed_in_the_commit_of_a_continuation(hook)
    assert project.git(project.run, "rev-parse", "HEAD~1") == stopped_at
    assert project.has("rebase-merge/stopped-sha")

    for _ in range(2):
        project.recover()
        outcome = project.plan()

    landed = project.landed()
    assert project.subjects(f"{target}..{landed}") == own, outcome
    assert project.git(project.run, "show", f"{landed}:list").split() == ["theirs", "ours"]
    assert not project.has("rebase-merge")
    assert not _complaints(warned)


def test_a_commit_other_than_the_prepared_one_is_not_published(project: _Picked) -> None:
    _a_conflict(project)
    target = project.git(project.run, "rev-parse", "main")
    project.stopped("rebase", "main")
    (project.run / "list").write_text("theirs\nours\n", encoding="utf-8")
    project.git(project.run, "add", "list")
    project.about_to_continue()
    project.killed_in_the_commit_of_a_continuation("post-commit")
    (project.run / "list").write_text("something else\n", encoding="utf-8")
    project.git(project.run, "add", "list")
    project.git(project.run, "commit", "-q", "--amend", "--no-edit")

    for _ in range(2):
        project.recover()

    assert project.has("rebase-merge")
    assert project.landed() == target


@pytest.mark.parametrize("number", range(16, 24))
def test_ralph_goes_on_only_when_git_can_delete_its_marks(project: _Picked, number: int) -> None:
    own = project.subjects("main..work")
    target = project.git(project.run, "rev-parse", "main")
    project.killed_at_change(number)
    project.recorded_as_ralphs(project.begun_at)
    shared = project.main / ".git/packed-refs.lock"
    shared.touch()

    outcome = project.recover()

    assert project.has("rebase-merge")
    assert outcome is not None
    assert str(shared) in (outcome.last_reason or "")
    assert shared.exists()

    shared.unlink()
    for _ in range(2):
        project.recover()
        project.plan()

    assert project.subjects(f"{target}..{project.landed()}") == own
    assert not project.has("CHERRY_PICK_HEAD")
    assert not project.has("REBASE_HEAD")


def test_a_change_the_target_already_has_lands_without_a_complaint(
    project: _Picked, warned: list[str]
) -> None:
    project.git(project.main, "cherry-pick", "work~2")

    project.plan()

    assert project.landed() == project.git(project.run, "rev-parse", "work")
    assert project.subjects("main").count("own one") == 1
    assert not _complaints(warned)


@pytest.mark.parametrize("gone", ["pre_feature_sha", "pre_target_sha"])
def test_a_state_git_no_longer_has_is_named_and_does_not_hold_the_landing(
    project: _Picked, warned: list[str], gone: str
) -> None:
    project.git(project.run, "rebase", "-q", "main")
    tip = project.git(project.run, "rev-parse", "work")
    record = IntegrationRecord(
        phase="integrated",
        target="main",
        pre_feature_sha=project.begun_at,
        pre_target_sha=project.git(project.main, "rev-parse", "main"),
        integrated_feature_sha=tip,
        feature_branch="work",
    )
    write_record(project.run, record.model_copy(update={gone: "1" * 40}))

    assert isinstance(fast_forward_target(project.run, "main", tip), ResolvedOutcome)

    assert project.landed() == tip
    assert len([line for line in warned if "1" * 40 in line]) == 1


@pytest.mark.parametrize(
    ("name", "left"),
    [
        ("author-script", "GIT_AUTHOR_NAME='Some"),
        ("author-script", ""),
        ("message", "ow"),
        ("message", ""),
        ("git-rebase-todo", ""),
        ("git-rebase-todo", "pick"),
        ("AUTO_MERGE", None),
    ],
)
def test_a_file_git_had_only_half_written_changes_no_commit_that_lands(
    project: _Picked, name: str, left: str | None
) -> None:
    _a_conflict(project)
    project.commit(project.run, "last.txt")
    project.begun_at = project.git(project.run, "rev-parse", "HEAD")
    target = project.git(project.run, "rev-parse", "main")
    before = project.named(project.begun_at)
    project.stopped("rebase", "main")
    file = project.git_dir() / ("" if name == "AUTO_MERGE" else "rebase-merge") / name
    file.unlink()
    if left is not None:
        file.write_text(left, encoding="utf-8")
    project.recorded_as_ralphs(project.begun_at)

    for _ in range(3):
        project.recover()
        outcome = project.plan(_ours("both"))

    if project.landed() == target:
        assert outcome is not None
        assert "git " in (outcome.last_reason or "")
    else:
        assert project.named("main") == before


def test_a_lost_message_comes_back_with_the_named_command(project: _Picked) -> None:
    _a_conflict(project)
    project.stopped("rebase", "main")
    (project.git_dir() / "rebase-merge/message").write_text("", encoding="utf-8")
    project.recorded_as_ralphs(project.begun_at)
    for _ in range(2):
        project.recover()
        outcome = project.plan(_ours("both"))
    assert outcome is not None
    command = (outcome.last_reason or "").split("`")[1]
    assert command.startswith("git log -1 --format=%B REBASE_HEAD > ")

    subprocess.run(["sh", "-c", command], cwd=project.run, check=True)
    for _ in range(2):
        project.recover()
        project.plan(_ours("both"))

    assert project.subjects("main")[-4:] == [*(f"own {own}" for own in _OWN), "the list is ours"]


@pytest.mark.parametrize("number", [2, 6, 11, 16, 21, 23])
def test_a_rebase_ralph_did_not_begin_stays_as_it_was_killed(project: _Picked, number: int) -> None:
    project.killed_at_change(number)
    folder = project.git_dir()
    todo_lock = folder / "rebase-merge/git-rebase-todo.lock"
    todo_lock.write_text("half", encoding="utf-8")
    project.killed_long_ago()
    target = project.git(project.run, "rev-parse", "main")
    found = _rebase_state(folder)

    for _ in range(2):
        outcome = project.recover()
        outcome = project.plan() or outcome

    assert _rebase_state(folder) == found
    assert todo_lock.exists()
    assert project.landed() == target
    assert outcome is not None


def _rebase_state(folder: Path) -> dict[str, bytes]:
    files = [*(folder / "rebase-merge").iterdir(), folder / "HEAD"]
    return {file.name: file.read_bytes() for file in files}
