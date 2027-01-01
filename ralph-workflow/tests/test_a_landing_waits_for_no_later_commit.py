from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git import git_command_queue
from ralph.git.git_run_result import GitRunResult
from ralph.pipeline import auto_integrate_ff, auto_integrate_rebase_merge
from ralph.pipeline.auto_integrate import auto_integrate_after_commit
from ralph.pipeline.auto_integrate_backup_refs import qualified_backup_ref
from ralph.pipeline.auto_integrate_planning import integrate_before_planning
from ralph.pipeline.auto_integrate_record import read_record, write_record
from ralph.pipeline.auto_integrate_recovery import recover_incomplete_integration
from ralph.pipeline.rebase_state import RebaseState
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.git.git_call_policy import GitCallClass
    from ralph.git.subprocess_runner import GitRunOptions

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_changes_that_were_set_aside_before_the_refusal_stay_named": (
        "the message names cherry-pick --no-commit now, because the restore command took back "
        "every commit that had landed since"
    ),
}

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]


class _Project:
    def __init__(self, base: Path) -> None:
        self.main = base / "main"
        self.run = base / "run"
        self.origin = base / "origin.git"
        self.main.mkdir()
        self.git(self.main, "init", "-qb", "main")
        self.git(self.main, "config", "user.name", "Test")
        self.git(self.main, "config", "user.email", "test@example.com")
        self.commit(self.main, "start.txt")
        self.git(self.main, "worktree", "add", "-qb", "work", str(self.run))
        self.blocker = self.main / "work.txt"

    def git(self, folder: Path, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=folder, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, folder: Path, name: str) -> str:
        (folder / name).write_text(f"{name}\n", encoding="utf-8")
        self.git(folder, "add", name)
        self.git(folder, "commit", "-qm", name)
        return self.git(folder, "rev-parse", "HEAD")

    def config(self, *, remote: bool = False, reclaim: bool = False) -> UnifiedConfig:
        return UnifiedConfig.model_validate(
            {
                "general": {
                    "auto_integrate_enabled": True,
                    "auto_integrate_remote_enabled": remote,
                    "auto_integrate_target": "main",
                    "auto_integrate_reclaim_target_worktree": reclaim,
                }
            }
        )

    def land(self, config: UnifiedConfig | None = None) -> RebaseState:
        outcome = auto_integrate_after_commit(
            config or self.config(),
            WorkspaceScope(self.run),
            RebaseState(),
            sleep=lambda _seconds: None,
        )
        assert outcome is not None
        return outcome

    def landed(self) -> str:
        return self.git(self.main, "rev-parse", "main")

    def refused(self) -> str:
        self.blocker.write_text("mine\n", encoding="utf-8")
        tip = self.commit(self.run, "work.txt")
        assert not self.land().fast_forwarded
        record = read_record(self.run)
        assert record is not None
        assert record.integrated_feature_sha == tip
        return tip


def _silence(monkeypatch: pytest.MonkeyPatch, silent: str) -> None:
    real = git_command_queue.route_run_git

    def _route(
        args: Sequence[str],
        *,
        cwd: Path | None,
        label: str,
        options: GitRunOptions | None = None,
        call_class: GitCallClass | None = None,
    ) -> GitRunResult:
        if label == silent:
            return GitRunResult(("git", *args), 128, "", "fatal: cannot read")
        return real(args, cwd=cwd, label=label, options=options, call_class=call_class)

    monkeypatch.setattr(git_command_queue, "route_run_git", _route)


@pytest.fixture
def project(tmp_path: Path) -> _Project:
    return _Project(tmp_path)


@pytest.mark.parametrize("later", [1, 2, 3])
@pytest.mark.parametrize("step", ["landing", "planning", "restart"])
def test_later_commits_land_together_with_a_refused_landing(
    project: _Project, step: str, later: int
) -> None:
    project.refused()
    for number in range(later):
        tip = project.commit(project.run, f"later{number}.txt")
    project.blocker.unlink()
    scope = WorkspaceScope(project.run)

    if step == "landing":
        project.land()
    elif step == "planning":
        integrate_before_planning(project.config(), scope, RebaseState())
    else:
        recover_incomplete_integration(scope, config=project.config())

    assert project.landed() == tip
    assert read_record(project.run) is None
    assert project.git(project.main, "for-each-ref", "refs/rebase-backup") == ""


def test_a_checkout_that_stays_blocked_never_stops_the_tries(project: _Project) -> None:
    before = project.landed()
    project.refused()
    for number in range(2):
        tip = project.commit(project.run, f"later{number}.txt")
        reason = project.land().last_reason
        assert reason is not None
        assert "withheld" not in reason
        record = read_record(project.run)
        assert record is not None
        assert record.integrated_feature_sha == tip
        assert project.landed() == before
        assert project.blocker.read_text(encoding="utf-8") == "mine\n"

    project.blocker.unlink()

    assert project.land().fast_forwarded
    assert project.landed() == tip


def test_a_target_that_moved_as_well_is_integrated_first(project: _Project) -> None:
    project.refused()
    project.commit(project.run, "later.txt")
    project.blocker.unlink()
    theirs = project.commit(project.main, "theirs.txt")

    assert project.land().fast_forwarded

    names = project.git(project.main, "ls-tree", "--name-only", "main").split()
    assert {"work.txt", "later.txt", "theirs.txt"} <= set(names)
    assert project.git(project.main, "merge-base", theirs, "main") == theirs


def test_the_default_setting_lands_the_later_commit_too(project: _Project) -> None:
    project.refused()
    tip = project.commit(project.run, "later.txt")

    assert project.land(project.config(reclaim=True)).fast_forwarded

    assert project.landed() == tip


def test_a_remote_gets_the_later_commit(project: _Project) -> None:
    project.git(project.main, "init", "-q", "--bare", "-b", "main", str(project.origin))
    project.git(project.main, "remote", "add", "origin", str(project.origin))
    project.git(project.main, "push", "-q", "origin", "main")
    project.refused()
    tip = project.commit(project.run, "later.txt")
    project.blocker.unlink()

    assert project.land(project.config(remote=True)).fast_forwarded

    assert project.git(project.origin, "rev-parse", "main") == tip


@pytest.mark.parametrize("way_out", ["same", "back"])
def test_a_rewritten_commit_names_a_way_out_that_works(project: _Project, way_out: str) -> None:
    before = project.landed()
    refused = project.refused()
    project.git(project.run, "commit", "--amend", "-qm", "reworded")
    rewritten = project.git(project.run, "rev-parse", "HEAD")
    project.blocker.unlink()

    reason = project.land().last_reason

    assert reason is not None
    assert project.landed() == before
    assert project.git(project.run, "rev-parse", "HEAD") == rewritten
    record = read_record(project.run)
    assert record is not None
    assert record.integrated_feature_sha == refused
    ways = [part for part in reason.split("`") if part.startswith("git merge")]
    assert ways == [f"git merge -s ours {refused}", f"git merge {refused}"]
    command = ways[0] if way_out == "same" else ways[1]
    project.git(project.run, *command.split()[1:], "--no-edit")

    assert project.land().fast_forwarded

    assert project.git(project.main, "show", "main:work.txt") == "work.txt"
    assert project.git(project.main, "merge-base", rewritten, "main") == rewritten


def test_dropped_work_can_still_be_brought_back(project: _Project) -> None:
    refused = project.refused()
    project.git(project.run, "reset", "-q", "--hard", "HEAD~1")
    project.commit(project.run, "other.txt")
    project.blocker.unlink()
    reason = project.land().last_reason or ""
    assert f"`git diff {refused} HEAD` shows the difference" in reason
    project.git(project.run, "merge", "-q", "--no-edit", "-s", "ours", refused)
    assert project.land().fast_forwarded
    assert not project.blocker.exists()

    assert f"`git cherry-pick {refused}`" in reason
    project.git(project.run, "cherry-pick", refused)

    assert project.land().fast_forwarded
    assert project.blocker.read_text(encoding="utf-8") == "work.txt\n"


def test_another_branch_never_lands_in_place_of_the_recorded_one(project: _Project) -> None:
    refused = project.refused()
    before = project.landed()
    project.git(project.run, "switch", "-qc", "other")
    project.commit(project.run, "other.txt")
    project.blocker.unlink()

    reason = project.land().last_reason or ""

    assert "commits of branch work wait to land on main, but branch other" in reason
    assert project.landed() == before
    assert "`git switch work`" in reason
    project.git(project.run, "switch", "-q", "work")
    assert project.land().fast_forwarded
    assert project.landed() == refused


@pytest.mark.parametrize("change", ["renamed", "deleted"])
def test_a_recorded_branch_that_is_gone_does_not_hold_the_landing(
    project: _Project, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    refused = project.refused()
    before = project.landed()
    if change == "renamed":
        project.git(project.run, "branch", "-m", "work", "other")
    else:
        project.git(project.run, "switch", "-qc", "other")
        project.git(project.run, "branch", "-qD", "work")
    tip = project.commit(project.run, "later.txt")

    with monkeypatch.context() as broken:
        _silence(broken, "recovery:recorded-branch")
        reason = project.land().last_reason
    assert reason == "recovery: feature tip changed or unreadable; landing withheld"
    record = read_record(project.run)
    assert record is not None
    assert record.integrated_feature_sha == refused

    assert not project.land().fast_forwarded
    record = read_record(project.run)
    assert record is not None
    assert record.integrated_feature_sha == tip
    assert record.feature_branch == "other"
    assert project.landed() == before

    project.blocker.unlink()
    assert project.land().fast_forwarded
    assert project.landed() == tip


def test_a_record_without_a_branch_name_still_moves_on(project: _Project) -> None:
    project.refused()
    record = read_record(project.run)
    assert record is not None
    assert record.feature_branch == "work"
    write_record(project.run, record.model_copy(update={"feature_branch": None}))
    tip = project.commit(project.run, "later.txt")
    project.blocker.unlink()

    assert project.land().fast_forwarded

    assert project.landed() == tip


def test_a_second_attempt_notes_the_branch_as_well(project: _Project) -> None:
    project.refused()
    record = read_record(project.run)
    assert record is not None
    write_record(project.run, record.model_copy(update={"feature_branch": None}))
    project.commit(project.main, "theirs.txt")

    assert not project.land().fast_forwarded

    record = read_record(project.run)
    assert record is not None
    assert record.integrated_feature_sha == project.git(project.run, "rev-parse", "HEAD")
    assert record.feature_branch == "work"


@pytest.mark.parametrize("why", ["detached", "owner", "operation", "target_reconcile"])
def test_an_unclear_position_keeps_the_record(project: _Project, why: str) -> None:
    refused = project.refused()
    project.commit(project.run, "later.txt")
    before = project.landed()
    record = read_record(project.run)
    assert record is not None
    if why == "detached":
        project.git(project.run, "switch", "-q", "--detach")
    elif why == "owner":
        record = record.model_copy(update={"owning_worktree": str(project.main)})
    elif why == "operation":
        folder = project.git(project.run, "rev-parse", "--absolute-git-dir")
        Path(folder, "CHERRY_PICK_HEAD").write_text(f"{refused}\n", encoding="utf-8")
    else:
        record = record.model_copy(update={"operation_kind": "target_reconcile"})
    write_record(project.run, record)

    recover_incomplete_integration(WorkspaceScope(project.run), config=project.config())

    kept = read_record(project.run)
    assert kept is not None
    assert kept.integrated_feature_sha == refused
    assert project.landed() == before


def test_the_backup_of_the_first_attempt_is_kept_until_it_landed(project: _Project) -> None:
    project.refused()
    record = read_record(project.run)
    assert record is not None
    backup = qualified_backup_ref(str(project.run), record.pre_feature_sha)
    project.commit(project.run, "later.txt")

    assert not project.land().fast_forwarded
    assert project.git(project.main, "rev-parse", backup) == record.pre_feature_sha

    project.blocker.unlink()
    assert project.land().fast_forwarded
    assert project.git(project.main, "for-each-ref", backup) == ""


@pytest.mark.parametrize("silent", ["git-is-ancestor", "git-unmerged-paths"])
def test_a_git_that_gives_no_answer_only_delays_the_landing(
    project: _Project, monkeypatch: pytest.MonkeyPatch, silent: str
) -> None:
    refused = project.refused()
    tip = project.commit(project.run, "later.txt")
    project.blocker.unlink()
    before = project.landed()
    with monkeypatch.context() as broken:
        _silence(broken, silent)
        reason = project.land().last_reason

    assert reason == "recovery: feature tip changed or unreadable; landing withheld"
    assert project.landed() == before
    record = read_record(project.run)
    assert record is not None
    assert record.integrated_feature_sha == refused

    assert project.land().fast_forwarded
    assert project.landed() == tip


def test_changes_that_were_set_aside_before_the_refusal_stay_named(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.blocker.write_text("mine\n", encoding="utf-8")
    project.commit(project.run, "work.txt")
    said: list[str] = []
    sink = logger.add(lambda message: said.append(str(message)), level="WARNING")
    with monkeypatch.context() as broken:
        broken.setattr(auto_integrate_ff, "fast_forward_via_worktree", lambda *_args: False)
        assert not project.land(project.config(reclaim=True)).fast_forwarded
    logger.remove(sink)
    assert not project.blocker.exists()
    (snapshot,) = project.git(
        project.main, "for-each-ref", "--format=%(refname)", "refs/ralph-reclaim"
    ).split()
    tip = project.commit(project.run, "later.txt")

    assert project.land(project.config(reclaim=True)).fast_forwarded

    assert project.landed() == tip
    assert project.git(project.main, "show", f"{snapshot}:work.txt") == "mine"
    assert any(f"cherry-pick --no-commit {snapshot}" in line for line in said)


def _refused_then_conflicting(project: _Project) -> str:
    refused = project.refused()
    project.blocker.write_text("theirs\n", encoding="utf-8")
    project.git(project.main, "add", "work.txt")
    project.git(project.main, "commit", "-qm", "clash")
    return refused


def _attempt(project: _Project, way: str) -> RebaseState | None:
    scope = WorkspaceScope(project.run)
    if way == "landing":
        return project.land()
    if way == "planning":
        return integrate_before_planning(
            project.config(), scope, RebaseState(), sleep=lambda _seconds: None
        )
    return recover_incomplete_integration(scope, config=project.config())


def _refs_with(project: _Project, commit: str) -> list[str]:
    return project.git(
        project.run, "for-each-ref", "--contains", commit, "--format=%(refname)"
    ).splitlines()


@pytest.mark.parametrize("way", ["landing", "planning", "restart"])
def test_the_conflict_is_reported_and_the_work_stays_held(project: _Project, way: str) -> None:
    refused = _refused_then_conflicting(project)

    outcome = _attempt(project, way)

    assert outcome is not None
    assert outcome.last_action == "conflict"
    assert outcome.last_reason == "rebase and endpoint merge both conflicted"
    assert outcome.recovery_record_retained
    record = read_record(project.run)
    assert record is not None
    assert record.reintegrate_pending
    assert record.pre_feature_sha == refused
    backup = qualified_backup_ref(str(project.run), refused)
    assert _refs_with(project, refused) == ["refs/heads/work", backup]
    assert project.git(project.run, "status", "--porcelain", "--untracked-files=no") == ""


@pytest.mark.parametrize("way", ["landing", "planning"])
def test_later_work_lands_with_it_once_the_conflict_is_gone(project: _Project, way: str) -> None:
    _refused_then_conflicting(project)
    _attempt(project, way)
    project.commit(project.run, "later.txt")
    still = _attempt(project, way)
    assert still is not None
    assert still.last_action == "conflict"

    project.git(project.main, "revert", "--no-edit", "HEAD")
    landed = _attempt(project, way)

    assert landed is not None
    assert landed.fast_forwarded
    assert project.git(project.main, "show", "main:work.txt") == "work.txt"
    assert project.git(project.main, "show", "main:later.txt") == "later.txt"


def test_a_resolver_that_comes_back_lands_the_refused_work(project: _Project) -> None:
    _refused_then_conflicting(project)
    _attempt(project, "landing")

    def _solve(root: Path, _target: str, _stop: object) -> bool:
        (root / "work.txt").write_text("both\n", encoding="utf-8")
        project.git(root, "add", "work.txt")
        return True

    landed = auto_integrate_after_commit(
        project.config(),
        WorkspaceScope(project.run),
        RebaseState(),
        rebase_stop_resolver=_solve,
        sleep=lambda _seconds: None,
    )

    assert landed is not None
    assert landed.fast_forwarded
    assert project.git(project.main, "show", "main:work.txt") == "both"


def test_a_merge_attempt_that_breaks_off_keeps_the_waiting_landing(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = _refused_then_conflicting(project)
    monkeypatch.setattr(
        auto_integrate_rebase_merge, "endpoint_merge_with_resolution", lambda *_args: None
    )

    outcome = project.land()

    assert outcome.last_action == "conflict"
    assert outcome.recovery_record_retained
    record = read_record(project.run)
    assert record is not None
    assert record.reintegrate_pending
    backup = qualified_backup_ref(str(project.run), refused)
    assert _refs_with(project, refused) == ["refs/heads/work", backup]
