from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.git.live_git_process import git_may_be_at_work
from ralph.git.rebase.half_started_rebase import half_started_rebase
from ralph.git.rebase.rebase_continuation import RebaseContinuationError, continue_rebase_at
from ralph.git.rebase.undo_half_started_rebase import undo_half_started_rebase
from ralph.git.subprocess_runner import run_git
from ralph.pipeline import run_loop
from ralph.pipeline.auto_integrate_planning import integrate_before_planning
from ralph.pipeline.auto_integrate_record import IntegrationRecord, write_record
from ralph.pipeline.auto_integrate_recovery import recover_incomplete_integration
from ralph.pipeline.integration_resolution import assess_tree_readiness
from ralph.pipeline.no_progress_hold import NoProgressHoldBackoff
from ralph.pipeline.rebase_state import RebaseState
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle
from ralph.recovery.controller import RecoveryController
from ralph.workspace.scope import WorkspaceScope
from tests.test_a_landing_waits_for_no_later_commit import _Project

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.git.subprocess_runner import GitRunOptions, GitRunResult
    from ralph.pipeline.conflict_resolution import RebaseStopResolver

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]

_LONG_AGO = 4000
_SECOND_LOOK = 2.0
_LOCKS = ("index.lock", "HEAD.lock")
_FEWEST_CALLS = 10
_KILL_GIT = "kill -9 $PPID"


class _Begun(_Project):
    def stopped(self, *command: str) -> None:
        done = subprocess.run(["git", *command], cwd=self.run, capture_output=True, check=False)
        assert done.returncode != 0

    def recorded_as_ralphs(self, before: str) -> None:
        write_record(
            self.run,
            IntegrationRecord(
                phase="integrating",
                target="main",
                pre_feature_sha=before,
                pre_target_sha=self.git(self.main, "rev-parse", "main"),
                feature_branch="work",
                resolving_rebase=True,
            ),
        )

    def plan(self, resolver: RebaseStopResolver | None = None) -> RebaseState | None:
        return integrate_before_planning(
            self.config(),
            WorkspaceScope(self.run),
            RebaseState(),
            rebase_stop_resolver=resolver,
            sleep=lambda _seconds: None,
        )

    def follow(self, outcome: RebaseState) -> bool:
        reason = outcome.last_reason or ""
        assert all(f"first delete {lock}." in reason for lock in self.locks())
        self.unlocked()
        (command,) = reason.split("`")[1::2]
        done = subprocess.run(command.split(), cwd=self.run, capture_output=True, check=False)
        return done.returncode == 0

    def has(self, state: str) -> bool:
        return (self.git_dir() / state).exists()

    def both_sides(self) -> None:
        for folder, name in ((self.main, "other.txt"), (self.run, "own.txt")):
            self.commit(folder, name)
        self.begun_at = self.git(self.run, "rev-parse", "HEAD")

    def git_dir(self) -> Path:
        return Path(self.git(self.run, "rev-parse", "--absolute-git-dir"))

    def killed_while_writing(self, name: str, *options: str) -> None:
        attributes = Path(self.git(self.run, "rev-parse", "--git-common-dir"), "info/attributes")
        attributes.parent.mkdir(exist_ok=True)
        attributes.write_text(f"{name} filter=stop\n", encoding="utf-8")
        self.stopped("-c", f"filter.stop.smudge={_KILL_GIT}", *options, "rebase", "main")
        attributes.unlink()
        self.killed_long_ago()

    def killed_before_head_moves(self) -> None:
        self.killed_when_head_is("prepared")

    def killed_when_head_is(self, moved: str) -> None:
        hooks = self.main.parent / "hooks"
        hooks.mkdir(exist_ok=True)
        hook = hooks / "reference-transaction"
        hook.write_text(
            f'#!/bin/sh\n[ "$1" = {moved} ] && grep -q " HEAD$" && {_KILL_GIT}\nexit 0\n',
            encoding="utf-8",
        )
        hook.chmod(0o755)
        self.stopped("-c", f"core.hooksPath={hooks}", "rebase", "main")
        self.killed_long_ago()

    def stopped_after_the_list(self) -> None:
        self.stopped("-c", f"sequence.editor={_KILL_GIT}; :", "rebase", "-i", "main")
        assert self.has("rebase-merge/git-rebase-todo")
        self.killed_long_ago()

    def killed_long_ago(self) -> None:
        past = time.time() - _LONG_AGO
        for lock in self.locks():
            os.utime(lock, (past, past))

    def locks(self) -> list[Path]:
        return [lock for name in _LOCKS if (lock := self.git_dir() / name).exists()]

    def unlocked(self) -> None:
        for lock in self.locks():
            lock.unlink()

    def status(self) -> str:
        return self.git(self.run, "status", "--porcelain")

    def recover(self) -> RebaseState | None:
        return recover_incomplete_integration(WorkspaceScope(self.run), config=self.config())

    def kept(self) -> list[str]:
        refs = self.git(self.run, "for-each-ref", "--format=%(refname)", "refs/ralph-kept/")
        return refs.splitlines()


@pytest.fixture
def project(tmp_path: Path) -> _Begun:
    begun = _Begun(tmp_path)
    begun.both_sides()
    return begun


def _everything(folder: Path) -> dict[str, tuple[int, str]]:
    return {
        str(path.relative_to(folder)): (
            path.lstat().st_mode,
            str(path.readlink()) if path.is_symlink() else path.read_bytes().hex(),
        )
        for path in sorted(folder.rglob("*"))
        if path.name != ".git"
        and ".agent" not in path.parts
        and (path.is_symlink() or path.is_file())
    }


def _stop(project: _Begun, moment: str) -> None:
    if moment == "list":
        project.stopped_after_the_list()
    elif moment == "HEAD":
        project.killed_before_head_moves()
    else:
        project.killed_while_writing(moment)


@pytest.mark.parametrize("moment", ["other.txt", "HEAD"])
def test_git_never_goes_on_with_a_rebase_that_has_not_reached_its_target(
    project: _Begun, moment: str
) -> None:
    _stop(project, moment)
    found = project.status()

    with pytest.raises(RebaseContinuationError, match="while it began a rebase"):
        continue_rebase_at(project.run)

    assert project.has("rebase-merge")
    assert project.status() == found


@pytest.mark.parametrize("killed_at", ["hash-object", "--reset", "read-tree", "checkout-index"])
def test_an_undo_that_was_killed_is_finished_by_the_next_start(
    project: _Begun, monkeypatch: pytest.MonkeyPatch, killed_at: str
) -> None:
    project.killed_before_head_moves()
    project.unlocked()
    project.recorded_as_ralphs(project.begun_at)

    def killed(
        args: Sequence[str], *, cwd: Path, label: str, options: GitRunOptions | None = None
    ) -> GitRunResult:
        if killed_at in args and (killed_at != "read-tree" or "--reset" not in args):
            raise KeyboardInterrupt
        return run_git(args, cwd=cwd, label=label, options=options)

    with monkeypatch.context() as patched:
        for module in ("rebase.undo_half_started_rebase", "kept_versions"):
            patched.setattr(f"ralph.git.{module}.run_git", killed)
        patched.setattr(
            "tempfile.TemporaryDirectory", partial(tempfile.TemporaryDirectory, delete=False)
        )
        with pytest.raises(KeyboardInterrupt):
            project.recover()
    assert list(project.git_dir().glob("rebase-merge/ralph-half-rebase-*"))

    project.recover()

    project.plan()
    assert not project.has("rebase-merge")
    assert project.landed() == project.git(project.run, "rev-parse", "work")
    names = project.git(project.run, "ls-tree", "--name-only", "main").split()
    assert {"own.txt", "other.txt", "start.txt"} <= set(names)
    assert {name for name in names if (project.run / name).exists()} == set(names)


@pytest.mark.parametrize("ralphs_own", [False, True])
def test_several_commits_never_conflict_with_their_own_branch(
    project: _Begun, ralphs_own: bool
) -> None:
    for text in ("first\n", "second\n"):
        (project.run / "own.txt").write_text(text, encoding="utf-8")
        project.git(project.run, "commit", "-qam", text.strip())
    project.begun_at = project.git(project.run, "rev-parse", "HEAD")
    project.stopped_after_the_list()
    assert project.status() == ""
    if ralphs_own:
        project.recorded_as_ralphs(project.begun_at)
    asked: list[str] = []

    def resolver(*_: object) -> bool:
        asked.append("asked")
        return False

    outcome = project.plan(resolver)

    assert not asked
    assert project.git(project.run, "diff", "--name-only", "--diff-filter=U") == ""
    if ralphs_own:
        project.plan(resolver)
        assert not asked
        assert not project.has("rebase-merge"), outcome
        assert project.landed() == project.git(project.run, "rev-parse", "work"), outcome
        assert project.git(project.run, "show", "main:own.txt") == "second"
    else:
        assert project.status() == ""
        assert outcome is not None
        assert project.follow(outcome)
    assert not project.has("rebase-merge")


@pytest.mark.parametrize("moment", ["other.txt", "HEAD"])
def test_ralphs_own_rebase_starts_afresh_and_lands_every_committed_file(
    project: _Begun, moment: str
) -> None:
    (project.run / "new.txt").write_text("not committed\n", encoding="utf-8")
    _stop(project, moment)
    assert "own.txt" in project.status() or "other.txt" in project.status()
    project.recorded_as_ralphs(project.begun_at)

    project.recover()
    project.plan()

    assert not project.has("rebase-merge")
    assert project.landed() == project.git(project.run, "rev-parse", "work")
    names = project.git(project.run, "ls-tree", "--name-only", "work").split()
    assert {"own.txt", "other.txt", "start.txt"} <= set(names)
    assert project.status().replace("?? .agent/", "").strip() == "?? new.txt"
    (kept,) = project.kept()
    parents = project.git(project.run, "rev-parse", f"{kept}^1", f"{kept}^2").split()
    assert parents[0] == project.begun_at


def test_a_file_only_the_branch_ignores_stays_private(project: _Begun) -> None:
    (project.main / ".gitignore").write_text(".agent/\n", encoding="utf-8")
    project.git(project.main, "add", "-A")
    project.git(project.main, "commit", "-qm", "the target ignores less")
    project.git(project.run, "merge", "-q", "main")
    (project.run / ".gitignore").write_text(".agent/\n.env\n", encoding="utf-8")
    project.git(project.run, "commit", "-qam", "the branch ignores .env")
    project.begun_at = project.git(project.run, "rev-parse", "HEAD")
    project.commit(project.main, "later.txt")
    private = project.run / ".env"
    private.write_text("the secret\n", encoding="utf-8")
    private.chmod(0o600)
    kept_private = private.stat()
    project.killed_before_head_moves()
    assert "?? .env" in project.status()
    project.recorded_as_ralphs(project.begun_at)

    project.recover()
    project.plan()

    now = private.stat()
    assert (now.st_ino, now.st_mode, now.st_mtime_ns) == (
        kept_private.st_ino,
        kept_private.st_mode,
        kept_private.st_mtime_ns,
    )
    assert private.read_text(encoding="utf-8") == "the secret\n"
    assert project.landed() == project.git(project.run, "rev-parse", "work")
    assert project.status() == ""
    (kept,) = project.kept()
    for commit in (kept, "main"):
        listed = project.git(project.run, "ls-tree", "-r", "--name-only", commit)
        assert ".env" not in listed
    secret = project.git(project.run, "hash-object", ".env")
    stored = ["git", "cat-file", "-e", secret]
    assert subprocess.run(stored, cwd=project.run, capture_output=True, check=False).returncode


@pytest.mark.parametrize("name", ["own.txt", "other.txt", "start.txt"])
def test_a_file_somebody_changed_since_keeps_everything_as_it_is(
    project: _Begun, name: str
) -> None:
    (project.main / "start.txt").write_text("theirs\n", encoding="utf-8")
    project.git(project.main, "commit", "-qam", "start")
    project.killed_before_head_moves()
    (project.run / name).write_text("work of somebody\n", encoding="utf-8")
    project.recorded_as_ralphs(project.begun_at)
    found = _everything(project.run)

    outcome = project.recover()

    assert outcome is not None
    assert outcome.recovery_record_retained
    assert name in (outcome.last_reason or "")
    assert _everything(project.run) == found
    assert project.has("rebase-merge")
    assert not project.kept()
    assert not assess_tree_readiness(project.run).development_dispatch_allowed


@pytest.mark.parametrize("recorded", [False, True])
def test_a_persons_rebase_is_left_alone_and_the_message_names_a_way_out(
    project: _Begun, recorded: bool
) -> None:
    clean = _everything(project.run)
    project.killed_while_writing("other.txt")
    if recorded:
        project.recorded_as_ralphs(project.git(project.main, "rev-parse", "main"))
    found = _everything(project.run)
    assert found != clean

    outcome = project.recover() if recorded else project.plan()

    assert outcome is not None
    assert _everything(project.run) == found
    assert project.has("rebase-merge")
    assert project.follow(outcome)
    assert {path: text for path, text in _everything(project.run).items() if path in clean} == clean
    assert not project.has("rebase-merge")


@pytest.mark.parametrize("recorded", [False, True])
def test_changes_git_had_set_aside_for_a_person_are_named_and_come_back(
    project: _Begun, recorded: bool
) -> None:
    (project.run / "start.txt").write_text("not committed\n", encoding="utf-8")
    project.killed_while_writing("other.txt", "-c", "rebase.autoStash=true")
    assert (project.run / "start.txt").read_text(encoding="utf-8") != "not committed\n"
    if recorded:
        project.recorded_as_ralphs(project.begun_at)

    outcome = project.recover() if recorded else project.plan()

    assert outcome is not None
    assert project.follow(outcome)
    assert (project.run / "start.txt").read_text(encoding="utf-8") == "not committed\n"
    assert not project.git(project.run, "stash", "list")


@pytest.mark.parametrize("names", [(), ("interactive",), ("interactive", "head-name", "onto")])
def test_a_rebase_that_changed_nothing_is_ended_whoever_began_it(
    project: _Begun, names: tuple[str, ...]
) -> None:
    folder = project.git_dir() / "rebase-merge"
    folder.mkdir()
    for name in names:
        text = {"head-name": "refs/heads/work", "onto": project.landed()}.get(name, "")
        (folder / name).write_text(f"{text}\n", encoding="utf-8")
    project.killed_long_ago()
    found = _everything(project.run)

    project.recover()

    assert not project.has("rebase-merge")
    assert _everything(project.run) == found
    assert project.git(project.run, "rev-parse", "work") == project.begun_at


@pytest.mark.parametrize("locked", [True, False])
def test_nothing_is_touched_while_a_git_process_may_be_at_work(
    project: _Begun, monkeypatch: pytest.MonkeyPatch, locked: bool
) -> None:
    _general_check_cannot_tell(monkeypatch)
    project.killed_while_writing("other.txt")
    project.recorded_as_ralphs(project.begun_at)
    if not locked:
        project.unlocked()
    found = _everything(project.run)
    left = project.locks()
    assert bool(left) is locked
    with subprocess.Popen(
        ["git", "cat-file", "--batch"], cwd=project.run, stdin=subprocess.PIPE
    ) as alive:
        outcome = project.recover()
        alive.kill()

    assert outcome is not None
    assert outcome.recovery_record_retained
    assert _everything(project.run) == found
    assert project.has("rebase-merge")
    assert project.locks() == left


def _general_check_cannot_tell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "ralph.git._lock_recovery.check_lock_holder",
        lambda *_, **__: SimpleNamespace(verdict="unknown", describe=lambda: "nobody knows"),
    )


@pytest.mark.parametrize("lock_is", ["orphaned", "young", "changing"])
def test_a_left_lock_goes_only_when_nobody_can_hold_it(
    project: _Begun, monkeypatch: pytest.MonkeyPatch, lock_is: str
) -> None:
    _general_check_cannot_tell(monkeypatch)
    project.killed_while_writing("other.txt")
    project.recorded_as_ralphs(project.begun_at)
    found = _everything(project.run)
    (lock,) = project.locks()
    if lock_is == "young":
        os.utime(lock)
    looks: list[float] = []

    def second_look(seconds: float) -> None:
        looks.append(seconds)
        if lock_is == "changing":
            lock.write_text("of somebody else", encoding="utf-8")

    monkeypatch.setattr(
        "ralph.pipeline._half_started_rebase_recovery.current_clock",
        lambda: SimpleNamespace(sleep=second_look),
    )

    outcome = project.recover()

    assert looks == ([] if lock_is == "young" else [_SECOND_LOOK])
    if lock_is == "orphaned":
        project.plan()
        assert project.landed() == project.git(project.run, "rev-parse", "work")
        return
    assert outcome is not None
    assert f"first delete {lock}." in (outcome.last_reason or "")
    assert lock.exists()
    assert _everything(project.run) == found
    project.recover()
    assert len(project.kept()) == 1
    (project.run / "other.txt").write_text("oth", encoding="utf-8")
    project.recover()
    assert len(project.kept()) == 2
    lock.unlink()
    project.recover()
    project.plan()
    assert project.landed() == project.git(project.run, "rev-parse", "work")


@pytest.mark.parametrize("there", ["before", "since"])
def test_a_left_lock_stays_while_a_git_program_is_at_work(
    project: _Begun, monkeypatch: pytest.MonkeyPatch, there: str
) -> None:
    _general_check_cannot_tell(monkeypatch)
    project.killed_while_writing("other.txt")
    project.recorded_as_ralphs(project.begun_at)
    (lock,) = project.locks()
    looks: list[float] = []
    programs: list[subprocess.Popen[bytes]] = []

    def begin() -> None:
        programs.append(
            subprocess.Popen(["git", "cat-file", "--batch"], cwd=project.run, stdin=subprocess.PIPE)
        )

    def end() -> None:
        for program in programs:
            program.kill()
            program.communicate()
        programs.clear()

    def second_look(seconds: float) -> None:
        looks.append(seconds)
        if there == "since":
            begin()
        else:
            end()

    monkeypatch.setattr(
        "ralph.pipeline._half_started_rebase_recovery.current_clock",
        lambda: SimpleNamespace(sleep=second_look),
    )
    if there == "before":
        begin()
    try:
        project.recover()
    finally:
        end()

    assert looks == ([] if there == "before" else [_SECOND_LOOK])
    assert lock.exists()
    assert project.has("rebase-merge")


@pytest.mark.parametrize(("state", "at_work"), [("S (sleeping)", True), ("Z (zombie)", False)])
def test_a_git_program_nobody_can_look_into_counts_until_it_has_ended(
    project: _Begun, tmp_path: Path, state: str, at_work: bool
) -> None:
    program = tmp_path / "proc" / "4711"
    program.mkdir(parents=True)
    (program / "comm").write_text("git\n", encoding="utf-8")
    (program / "status").write_text(f"State:\t{state}\n", encoding="utf-8")
    (program / "cwd").write_text("not a link, so it cannot be read", encoding="utf-8")

    found = git_may_be_at_work(project.run, project.git_dir(), proc_root=program.parent)

    assert found is at_work


def test_a_git_program_that_reaches_the_project_from_elsewhere_counts(
    project: _Begun, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "inner").mkdir(parents=True)
    git_dir = project.git_dir()
    reached = os.path.relpath(git_dir, elsewhere / "inner")

    with subprocess.Popen(
        ["git", "-C", "inner", f"--git-dir={reached}", "cat-file", "--batch-check"],
        cwd=elsewhere,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as program:
        assert program.stdin is not None
        assert program.stdout is not None
        program.stdin.write(b"HEAD\n")
        program.stdin.flush()
        assert b"commit" in program.stdout.readline()
        while_it_runs = git_may_be_at_work(project.run, git_dir)
        program.stdin.close()
        program.wait()

    assert while_it_runs
    assert not git_may_be_at_work(project.run, git_dir)


def test_a_rebase_killed_while_it_set_changes_aside_is_not_just_ended(project: _Begun) -> None:
    folder = project.git_dir() / "rebase-merge"
    folder.mkdir()
    (folder / "autostash").touch()

    outcome = project.plan()

    assert outcome is not None
    assert "while it began a rebase" in (outcome.last_reason or "")
    assert project.has("rebase-merge")


def test_only_the_two_locks_of_this_worktree_are_removed(
    project: _Begun, monkeypatch: pytest.MonkeyPatch
) -> None:
    _general_check_cannot_tell(monkeypatch)
    project.killed_while_writing("other.txt")
    project.recorded_as_ralphs(project.begun_at)
    common = project.main / ".git"
    others = [common / "index.lock", common / "HEAD.lock", common / "refs/heads/other.lock"]
    past = time.time() - _LONG_AGO
    for lock in others:
        lock.touch()
        os.utime(lock, (past, past))

    project.recover()

    assert not project.has("rebase-merge")
    assert not project.locks()
    assert all(lock.exists() for lock in others)


@pytest.mark.parametrize("recorded", [False, True])
def test_no_agent_starts_while_a_rebase_has_only_begun(
    project: _Begun, monkeypatch: pytest.MonkeyPatch, recorded: bool
) -> None:
    project.killed_before_head_moves()
    (project.run / "other.txt").write_text("work of somebody\n", encoding="utf-8")
    if recorded:
        project.recorded_as_ralphs(project.begun_at)
    asked: list[str] = []
    for agent in (
        "run_loop._resolve_retained_conflict",
        "_pending_merge_repair.repair_pending_merge",
        "_integration_diagnostic.diagnose_retained_integration",
    ):
        monkeypatch.setattr(f"ralph.pipeline.{agent}", lambda *_, **__: asked.append("asked"))
    ctx = SimpleNamespace(
        config=project.config(),
        workspace_scope=WorkspaceScope(project.run),
        policy_bundle=cached_default_policy_bundle(),
        active_display=None,
        retained_hold_backoff=NoProgressHoldBackoff(),
        sleep=lambda _seconds: None,
        pipeline_deps=MagicMock(),
        registry={},
        display_context=None,
        controller=RecoveryController(),
        latest_state=[],
    )
    state = PipelineState(phase="development_commit_review")
    for _round in range(3):
        held = run_loop.block_unresolved_integration(state, ctx, state.phase)
        assert held is not None
        state = held[0]

    assert not asked
    assert project.has("rebase-merge")


def _special_files(project: _Begun) -> None:
    for folder, side in ((project.main, "theirs"), (project.run, "ours")):
        (folder / ".gitattributes").write_text(
            f"*.crlf text eol=crlf\n*.{side} text eol=crlf\n", encoding="utf-8"
        )
        for name in ("a.crlf", "b.theirs", "c.ours", f"with space-{side}", "\u00fc.txt"):
            (folder / name).write_text(f"{side}\nmore\n", encoding="utf-8")
        (folder / "run.sh").write_text("same\n", encoding="utf-8")
        (folder / "run.sh").chmod(0o755 if side == "theirs" else 0o644)
        (folder / "link").symlink_to(side)
        alike = folder / "alike"
        alike.mkdir()
        (alike / ".gitattributes").write_text("* text eol=crlf\n", encoding="utf-8")
        (alike / "text").write_text(f"{side}\n", encoding="utf-8")
        if side == "theirs":
            (folder / "only-theirs").mkdir()
            (folder / "only-theirs/text").write_text(side, encoding="utf-8")
        nested = folder / ("name" if side == "ours" else "name/inside/deep.txt")
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_text(side, encoding="utf-8")
        project.git(folder, "add", "-A")
        project.git(folder, "commit", "-qm", side)
        project.git(folder, "rm", "-rq", "--cached", ".")
        project.git(folder, "reset", "-q", "--hard")
    project.begun_at = project.git(project.run, "rev-parse", "HEAD")


@pytest.mark.parametrize("moment", ["other.txt", "HEAD"])
def test_links_modes_line_endings_and_folders_come_back_exactly(
    project: _Begun, moment: str
) -> None:
    _special_files(project)
    before = _everything(project.run)
    _stop(project, moment)
    assert _everything(project.run) != before
    project.unlocked()
    half = half_started_rebase(project.run)
    assert half is not None

    assert undo_half_started_rebase(project.run, half) == ""

    assert _everything(project.run) == before
    assert not (project.run / "only-theirs").exists()
    assert project.status() == ""
    (kept,) = project.kept()
    shown = project.git(project.run, "ls-tree", "-r", "-z", "--name-only", kept)
    assert "worktree/.gitattributes" in shown.split("\0")


@pytest.mark.parametrize("moment", ["list", "a.txt", "zz.txt", "HEAD"])
@pytest.mark.parametrize("leads_to", ["tracked", "ignored", "outside"])
@pytest.mark.parametrize("target_has", ["folder", "link"])
def test_no_file_behind_a_link_is_taken_for_one_of_the_branch(
    project: _Begun, moment: str, leads_to: str, target_has: str
) -> None:
    place = {"outside": project.main.parent / "outside"}.get(leads_to, project.run / leads_to)
    (project.main / ".gitignore").write_text("ignored\n.agent/\n", encoding="utf-8")
    for folder in (place, project.main / "tracked"):
        folder.mkdir()
        (folder / "x.txt").write_text("same settings\n", encoding="utf-8")
    project.git(project.main, "add", "-A")
    project.git(project.main, "commit", "-qm", "shared")
    for side in ("folder", "link") if target_has == "link" else ("link", "folder"):
        config = project.main / "config"
        if side == "link":
            shutil.rmtree(config, ignore_errors=True)
            config.symlink_to(f"../{place.name}" if leads_to == "outside" else leads_to)
        else:
            config.unlink(missing_ok=True)
            config.mkdir()
            (config / "x.txt").write_text("same settings\n", encoding="utf-8")
        if side == target_has:
            shutil.rmtree(project.run / "tracked", ignore_errors=True)
            project.git(project.run, "reset", "-q", "--hard", "main")
            project.commit(project.run, "mine.txt")
            project.begun_at = project.git(project.run, "rev-parse", "HEAD")
            for name in ("a.txt", "zz.txt"):
                (project.main / name).write_text(name, encoding="utf-8")
        project.git(project.main, "add", "-A")
        project.git(project.main, "commit", "-qm", side)
    before = _everything(project.run)
    _stop(project, moment)
    project.recorded_as_ralphs(project.begun_at)

    assert _undone(project)

    assert (place / "x.txt").read_text(encoding="utf-8") == "same settings\n"
    assert _everything(project.run) == before
    assert project.status() == ""
    assert not project.has("rebase-merge")
    project.recover()
    project.plan()
    assert (place / "x.txt").read_text(encoding="utf-8") == "same settings\n"
    assert project.landed() == project.git(project.run, "rev-parse", "work")
    assert project.git(project.run, "show", "main:mine.txt")


def test_an_undo_that_stops_halfway_says_so_and_names_what_it_kept(
    project: _Begun, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.killed_before_head_moves()
    project.unlocked()
    half = half_started_rebase(project.run)
    assert half is not None

    def full(
        args: Sequence[str], *, cwd: Path, label: str, options: GitRunOptions | None = None
    ) -> GitRunResult:
        if "checkout-index" in args:
            raise OSError("no space left")
        return run_git(args, cwd=cwd, label=label, options=options)

    monkeypatch.setattr("ralph.git.rebase.undo_half_started_rebase.run_git", full)

    told = undo_half_started_rebase(project.run, half)

    (kept,) = project.kept()
    assert "could not finish" in told
    assert kept in told
    assert "no space left" in told
    assert "Nothing was changed" not in told


def test_a_submodule_that_differs_keeps_everything_as_it_is(project: _Begun) -> None:
    module = project.git(project.main, "rev-parse", "main")
    project.git(project.main, "update-index", "--add", "--cacheinfo", f"160000,{module},module")
    project.git(project.main, "commit", "-qm", "module")
    project.killed_before_head_moves()
    found = _everything(project.run)
    project.unlocked()
    half = half_started_rebase(project.run)
    assert half is not None

    assert "submodules differ" in undo_half_started_rebase(project.run, half)

    assert _everything(project.run) == found
    assert project.has("rebase-merge")


def test_what_somebody_staged_since_stays_staged(project: _Begun) -> None:
    project.killed_before_head_moves()
    project.unlocked()
    (project.run / "staged.txt").write_text("staged\n", encoding="utf-8")
    project.git(project.run, "add", "staged.txt")
    staged = project.git(project.run, "ls-files", "--stage")
    found = _everything(project.run)
    half = half_started_rebase(project.run)
    assert half is not None

    assert "changes of neither branch" in undo_half_started_rebase(project.run, half)

    assert project.git(project.run, "ls-files", "--stage") == staged
    assert _everything(project.run) == found
    assert project.has("rebase-merge")


def test_a_rebase_that_has_reached_its_target_is_not_half_started(project: _Begun) -> None:
    project.killed_when_head_is("committed")
    project.unlocked()
    assert project.has("rebase-merge")
    assert project.git(project.run, "rev-parse", "HEAD") != project.begun_at

    assert half_started_rebase(project.run) is None


def test_a_rebase_stopped_at_a_conflict_is_not_half_started(project: _Begun) -> None:
    for folder in (project.main, project.run):
        (folder / "start.txt").write_text(f"{folder.name}\n", encoding="utf-8")
        project.git(folder, "commit", "-qam", "both")
    project.stopped("rebase", "main")
    project.git(project.run, "symbolic-ref", "HEAD", "refs/heads/work")
    assert project.has("rebase-merge")

    assert half_started_rebase(project.run) is None


def test_a_file_git_had_only_half_written_comes_back(project: _Begun) -> None:
    project.killed_before_head_moves()
    (project.run / "other.txt").write_text("oth", encoding="utf-8")
    project.unlocked()
    half = half_started_rebase(project.run)
    assert half is not None

    assert undo_half_started_rebase(project.run, half) == ""

    assert project.status() == ""
    (kept,) = project.kept()
    assert project.git(project.run, "show", f"{kept}:worktree/other.txt") == "oth"


@pytest.mark.parametrize("dies", [False, True])
def test_the_undo_can_stop_at_every_git_call_and_begin_again(
    project: _Begun, monkeypatch: pytest.MonkeyPatch, dies: bool
) -> None:
    before = _everything(project.run)
    outside = project.main.parent / "outside"
    outside.mkdir()
    (outside / "file").write_text("of a person", encoding="utf-8")
    calls = 0
    stop_at = 0

    def counted(
        args: Sequence[str], *, cwd: Path, label: str, options: GitRunOptions | None = None
    ) -> GitRunResult:
        nonlocal calls
        calls += 1
        if calls == stop_at:
            if dies:
                raise KeyboardInterrupt
            raise OSError("git could not be started")
        return run_git(args, cwd=cwd, label=label, options=options)

    for module in ("undo_half_started_rebase", "half_started_rebase"):
        monkeypatch.setattr(f"ralph.git.rebase.{module}.run_git", counted)
    monkeypatch.setattr("ralph.git.kept_versions.run_git", counted)
    finished = False
    while not finished:
        stop_at += 1
        calls = 0
        project.killed_before_head_moves()
        left = project.git_dir() / "rebase-merge/ralph-half-rebase-left"
        (left / "old.git").mkdir(parents=True)
        (left / "old.git/HEAD").write_text("left by a killed Ralph", encoding="utf-8")
        (left / "link").symlink_to(outside)
        finished = _undone(project)
        assert finished or project.has("rebase-merge")
        stopped, stop_at = stop_at, 0
        assert finished or _undone(project)
        stop_at = stopped
        assert _everything(project.run) == before
        assert project.status() == ""
        assert not project.has("rebase-merge")
        assert not list(project.git_dir().rglob("ralph-half-rebase-*"))
        assert (outside / "file").read_text(encoding="utf-8") == "of a person"
    assert stop_at > _FEWEST_CALLS


def _undone(project: _Begun) -> bool:
    try:
        project.unlocked()
        half = half_started_rebase(project.run)
        assert half is not None
        return undo_half_started_rebase(project.run, half) == ""
    except (KeyboardInterrupt, OSError):
        return False
