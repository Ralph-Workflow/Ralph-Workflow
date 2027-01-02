from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.pipeline.auto_integrate import auto_integrate_after_commit
from ralph.pipeline.auto_integrate_catchup import AutoIntegrateCatchupWorker
from ralph.pipeline.auto_integrate_record import read_record
from ralph.pipeline.auto_integrate_recovery import recover_incomplete_integration
from ralph.pipeline.auto_integrate_remote_constants import (
    REMOTE_ALREADY_CURRENT,
    REMOTE_PUSHED,
)
from ralph.pipeline.landing_past_checkout import LandedPastCheckout, land_past_checkout
from ralph.pipeline.rebase_state import RebaseState
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from ralph.pipeline.conflict_resolution import RebaseStop, RebaseStopResolver

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]


class _Project:
    def __init__(self, base: Path) -> None:
        self.base = base
        self.origin = base / "origin.git"
        self.main = base / "main"
        self.run = base / "run"
        self.main.mkdir()
        self.git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(self.main, "init", "-qb", "main")
        self.git(self.main, "config", "user.name", "Ralph Test")
        self.git(self.main, "config", "user.email", "test@ralph.internal")
        self.commit(self.main, "base.txt", "base\n")
        self.git(self.main, "remote", "add", "origin", str(self.origin))
        self.git(self.main, "push", "-q", "-u", "origin", "main")
        self.git(self.main, "worktree", "add", "-q", "-b", "feature", str(self.run))

    def git(self, at: Path, *args: str, check: bool = True) -> str:
        done = subprocess.run(
            ["git", *args], cwd=at, check=check, capture_output=True, text=True, timeout=20
        )
        return done.stdout.strip()

    def commit(self, at: Path, name: str, text: str) -> str:
        (at / name).write_text(text, encoding="utf-8")
        self.git(at, "add", "-A", "-f")
        self.git(at, "commit", "-qm", f"adds {name}")
        return self.git(at, "rev-parse", "HEAD")

    def config(self, *, remote: bool = True) -> UnifiedConfig:
        return UnifiedConfig.model_validate(
            {
                "general": {
                    "auto_integrate_enabled": True,
                    "auto_integrate_remote_enabled": remote,
                    "auto_integrate_target": "main",
                    "auto_integrate_reclaim_target_worktree": False,
                }
            }
        )

    def land(
        self,
        *,
        at: Path | None = None,
        remote: bool = True,
        resolver: RebaseStopResolver | None = None,
    ) -> RebaseState:
        outcome = auto_integrate_after_commit(
            self.config(remote=remote),
            WorkspaceScope(at or self.run),
            RebaseState(),
            rebase_stop_resolver=resolver,
            sleep=lambda _seconds: None,
            jitter=lambda: 0.0,
        )
        assert outcome is not None
        return outcome

    def on_origin(self) -> str:
        return self.git(self.origin, "rev-parse", "main")

    def someone_pushes(self, name: str) -> str:
        other = self.base / "other"
        if not other.exists():
            self.git(self.base, "clone", "-q", str(self.origin), str(other))
            self.git(other, "config", "user.name", "Someone")
            self.git(other, "config", "user.email", "someone@ralph.internal")
        self.git(other, "pull", "-q", "--rebase")
        sha = self.commit(other, name, "from someone else\n")
        self.git(other, "push", "-q")
        return sha


def _edit(project: _Project) -> Callable[[], object]:
    mine = project.main / "work.txt"
    mine.write_text("mine\n", encoding="utf-8")
    return mine.unlink


def _repository(project: _Project) -> Callable[[], object]:
    (project.main / ".git" / "info" / "exclude").write_text("work.txt\n", encoding="utf-8")
    inner = project.main / "work.txt"
    inner.mkdir()
    project.git(inner, "init", "-q")
    return lambda: inner.rename(project.base / "moved")


def _open_merge(project: _Project) -> Callable[[], object]:
    head = project.main / ".git" / "MERGE_HEAD"
    head.write_text(project.git(project.main, "rev-parse", "HEAD") + "\n", encoding="utf-8")
    return head.unlink


_OBSTACLES = {"edit": _edit, "repository": _repository, "merge": _open_merge}


@pytest.fixture
def project(tmp_path: Path) -> _Project:
    base = tmp_path / uuid4().hex
    base.mkdir()
    return _Project(base)


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    said: list[str] = []
    sink = logger.add(lambda message: said.append(str(message)), level="WARNING")
    yield said
    logger.remove(sink)


@pytest.mark.parametrize("obstacle", sorted(_OBSTACLES))
def test_the_commits_reach_origin_and_the_local_branch_catches_up(
    project: _Project, warnings: list[str], obstacle: str
) -> None:
    before = project.git(project.main, "rev-parse", "main")
    clear = _OBSTACLES[obstacle](project)
    tip = project.commit(project.run, "work.txt", "landed\n")

    landed = project.land()

    assert project.on_origin() == tip
    assert landed.fast_forwarded
    assert landed.last_pushed_sha == tip
    assert read_record(project.run) is None
    assert project.git(project.main, "rev-parse", "main") == before
    (said,) = [line for line in warnings if "are pushed to origin/main" in line]
    assert str(project.main) in said

    assert project.land().fast_forwarded
    assert len([line for line in warnings if "are pushed to origin/main" in line]) == 1

    clear()
    _ticks(project, 1)
    assert project.git(project.main, "rev-parse", "main") == tip
    assert (project.main / "work.txt").read_text(encoding="utf-8") == "landed\n"

    (project.main / "more.txt").write_text("mine\n", encoding="utf-8")
    project.commit(project.run, "more.txt", "landed\n")
    assert project.land().fast_forwarded
    said = [line for line in warnings if "are pushed to origin/main" in line]
    assert len(said) == 2


def _ticks(project: _Project, count: int) -> None:
    waits = iter([False] * count + [True])
    worker = AutoIntegrateCatchupWorker(
        project.config(), project.run, interval_seconds=0.01, wait=lambda _s: next(waits)
    )
    worker.run()


def test_the_local_branch_still_catches_up_after_many_ticks(project: _Project) -> None:
    clear = _edit(project)
    tip = project.commit(project.run, "work.txt", "landed\n")
    project.land()

    _ticks(project, 6)
    assert (project.main / "work.txt").read_text(encoding="utf-8") == "mine\n"
    clear()
    _ticks(project, 1)

    assert project.git(project.main, "rev-parse", "main") == tip


def test_commits_of_others_are_integrated_before_the_push(project: _Project) -> None:
    _edit(project)
    theirs = project.someone_pushes("theirs.txt")
    project.commit(project.run, "work.txt", "landed\n")

    assert project.land().fast_forwarded

    tip = project.on_origin()
    assert tip == project.git(project.run, "rev-parse", "HEAD")
    assert project.git(project.origin, "rev-list", "--count", "main") == "3"
    project.git(project.origin, "merge-base", "--is-ancestor", theirs, tip)


def test_the_project_check_runs_on_the_pushed_commit(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit(project)
    project.someone_pushes("theirs.txt")
    project.commit(project.run, "work.txt", "landed\n")
    checked: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "ralph.pipeline.publication_gate.check_publication_gate",
        lambda _root, commit: checked.append((commit, project.on_origin())),
    )

    project.land()

    assert checked == [(project.on_origin(), project.on_origin())]


@pytest.mark.parametrize("breaks", [True, False])
def test_a_project_check_that_ralph_could_not_run_is_noted(
    project: _Project, monkeypatch: pytest.MonkeyPatch, breaks: bool
) -> None:
    _edit(project)
    project.commit(project.run, "work.txt", "landed\n")

    def check(_root: Path, _commit: str) -> None:
        if breaks:
            raise OSError("no temporary folder")

    monkeypatch.setattr("ralph.pipeline.publication_gate.check_publication_gate", check)

    outcome = project.land()

    assert outcome.fast_forwarded
    assert outcome.last_pushed_sha == project.on_origin()
    assert outcome.gate_did_not_run is breaks


def test_the_project_check_waits_while_the_run_has_uncommitted_work(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit(project)
    policy = "docs/ralph-workflow-policy/verification-policy.md"
    (project.run / policy).parent.mkdir(parents=True)
    project.commit(project.run, policy, "RALPH-FACT: authoritative_verify_command: `true`\n")
    project.commit(project.run, "work.txt", "landed\n")
    (project.run / "base.txt").write_text("not committed yet\n", encoding="utf-8")
    checked: list[str] = []
    monkeypatch.setattr(
        "ralph.pipeline.publication_gate.check_publication_gate",
        lambda _root, commit: checked.append(commit),
    )

    outcome = project.land()

    assert outcome.last_pushed_sha == project.on_origin()
    assert outcome.gate_did_not_run
    assert checked == []


def test_the_project_check_runs_on_a_commit_that_was_integrated_twice(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _edit(project)
    project.someone_pushes("both.txt")
    project.commit(project.run, "both.txt", "from the run\n")
    project.commit(project.run, "work.txt", "landed\n")
    checked: list[str] = []
    monkeypatch.setattr(
        "ralph.pipeline.publication_gate.check_publication_gate",
        lambda _root, commit: checked.append(commit),
    )

    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        (root / "both.txt").write_text("from both\n", encoding="utf-8")
        project.someone_pushes("late.txt")
        return True

    assert project.land(resolver=_resolve).fast_forwarded

    assert project.git(project.origin, "show", "main:late.txt") == "from someone else"
    assert checked == [project.on_origin()]


def test_two_runs_land_one_after_the_other(project: _Project) -> None:
    _edit(project)
    second = project.base / "second"
    project.git(project.main, "worktree", "add", "-q", "-b", "second", str(second))
    project.commit(project.run, "work.txt", "landed\n")
    project.commit(second, "second.txt", "landed too\n")

    assert project.land().fast_forwarded
    assert project.land(at=second).fast_forwarded
    assert project.land().fast_forwarded

    assert project.git(project.origin, "rev-list", "--count", "main") == "3"
    assert project.on_origin() == project.git(second, "rev-parse", "HEAD")


@pytest.mark.parametrize("overlap", [True, False])
def test_three_landings_in_a_row_reach_origin(project: _Project, overlap: bool) -> None:
    clear = _edit(project)
    project.commit(project.run, "work.txt", "landed\n")
    assert project.land().fast_forwarded
    for number, tick in ((2, True), (3, False)):
        tip = project.commit(project.run, "work.txt" if overlap else f"{number}.txt", f"{number}\n")
        landed = project.land()
        assert landed.fast_forwarded
        assert landed.last_pushed_sha == tip
        assert project.on_origin() == tip
        assert (project.main / "work.txt").read_text(encoding="utf-8") == "mine\n"
        if tick:
            _ticks(project, 1)
        project.git(project.main, "merge-base", "--is-ancestor", "main", "origin/main")

    clear()
    _ticks(project, 1)
    assert project.git(project.main, "rev-parse", "main") == project.on_origin()


def test_a_checkout_that_is_free_again_never_diverges_from_origin(project: _Project) -> None:
    clear = _edit(project)
    second = project.base / "second"
    project.git(project.main, "worktree", "add", "-q", "-b", "second", str(second))
    project.commit(project.run, "work.txt", "landed\n")
    assert project.land().fast_forwarded
    project.commit(second, "second.txt", "landed too\n")
    clear()

    assert project.land(at=second).fast_forwarded

    assert project.git(project.main, "rev-parse", "main") == project.on_origin()
    assert project.git(project.origin, "rev-list", "--count", "main") == "3"


@pytest.mark.parametrize("pushed", [True, False])
def test_a_run_killed_around_the_push_is_finished_by_the_next_start(
    project: _Project, pushed: bool
) -> None:
    _edit(project)
    tip = project.commit(project.run, "work.txt", "landed\n")
    refusing = project.origin / "hooks" / "pre-receive"
    refusing.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    refusing.chmod(0o755)
    assert not project.land().fast_forwarded
    assert read_record(project.run) is not None
    refusing.unlink()
    if pushed:
        project.git(project.run, "push", "-q", "origin", f"{tip}:refs/heads/main")

    recovered = recover_incomplete_integration(WorkspaceScope(project.run), config=project.config())

    assert recovered is not None
    assert recovered.fast_forwarded
    assert project.on_origin() == tip
    assert read_record(project.run) is None


def test_a_run_killed_in_a_conflict_with_origin_is_finished_by_the_next_start(
    project: _Project,
) -> None:
    _edit(project)
    project.commit(project.run, "work.txt", "landed\n")
    assert project.land().fast_forwarded
    before = project.git(project.main, "rev-parse", "main")
    project.someone_pushes("theirs.txt")
    theirs = project.someone_pushes("both.txt")
    project.commit(project.run, "both.txt", "from the run\n")

    def _killed(_root: Path, _target: str, _stop: RebaseStop) -> bool:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        project.land(resolver=_killed)
    assert read_record(project.run) is not None

    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        (root / "both.txt").write_text("from both\n", encoding="utf-8")
        return True

    recovered = recover_incomplete_integration(
        WorkspaceScope(project.run), config=project.config(), rebase_stop_resolver=_resolve
    )

    assert recovered is not None
    assert recovered.fast_forwarded
    assert read_record(project.run) is None
    assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")
    project.git(project.origin, "merge-base", "--is-ancestor", theirs, "main")
    assert project.git(project.origin, "show", "main:both.txt") == "from both"
    assert project.git(project.main, "rev-parse", "main") == before


def test_a_run_killed_after_the_conflict_was_solved_is_finished_by_the_next_start(
    project: _Project,
) -> None:
    _edit(project)
    project.someone_pushes("theirs.txt")
    project.someone_pushes("both.txt")
    project.commit(project.run, "both.txt", "from the run\n")
    project.commit(project.run, "work.txt", "landed\n")

    def _solved_and_killed(root: Path, _target: str, _stop: RebaseStop) -> bool:
        (root / "both.txt").write_text("from both\n", encoding="utf-8")
        project.git(root, "add", "both.txt")
        project.git(root, "-c", "core.editor=true", "rebase", "--continue")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        project.land(resolver=_solved_and_killed)
    solved = project.git(project.run, "rev-parse", "HEAD")

    recovered = recover_incomplete_integration(WorkspaceScope(project.run), config=project.config())

    assert recovered is not None
    assert recovered.fast_forwarded
    assert project.on_origin() == solved
    assert read_record(project.run) is None


def test_the_next_start_integrates_a_newer_origin_before_it_moves_the_local_branch(
    project: _Project,
) -> None:
    clear = _open_merge(project)
    refusing = project.origin / "hooks" / "pre-receive"
    refusing.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    refusing.chmod(0o755)
    project.commit(project.run, "other.txt", "landed\n")
    assert not project.land().fast_forwarded
    refusing.unlink()
    clear()
    _edit(project)
    before = project.git(project.main, "rev-parse", "main")
    theirs = project.someone_pushes("work.txt")

    recovered = recover_incomplete_integration(WorkspaceScope(project.run), config=project.config())

    assert recovered is not None
    assert recovered.fast_forwarded
    assert project.git(project.main, "rev-parse", "main") == before
    assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")
    project.git(project.origin, "merge-base", "--is-ancestor", theirs, "main")


def test_commits_seen_on_origin_earlier_are_not_integrated_without_a_fresh_answer(
    project: _Project,
) -> None:
    _edit(project)
    project.someone_pushes("theirs.txt")
    project.git(project.main, "fetch", "-q", "origin")
    project.origin.rename(project.base / "gone.git")
    tip = project.commit(project.run, "work.txt", "landed\n")

    assert not project.land().fast_forwarded

    assert project.git(project.run, "rev-parse", "HEAD") == tip


def test_a_commit_that_reached_origin_meanwhile_is_not_integrated_again(project: _Project) -> None:
    _edit(project)
    tip = project.commit(project.run, "work.txt", "landed\n")
    blocked = project.land(remote=False).last_reason
    assert blocked is not None
    project.git(project.run, "push", "-q", "origin", f"{tip}:refs/heads/main")
    theirs = project.someone_pushes("theirs.txt")
    asked: list[str] = []

    def integrate(remote_target: str, _tip: str) -> str:
        asked.append(remote_target)
        return tip

    landed = land_past_checkout(project.config(), project.run, "main", tip, blocked, integrate)

    assert landed == LandedPastCheckout(tip, "origin", pushed=False)
    assert asked == []
    assert project.on_origin() == theirs


def test_newer_commits_on_origin_are_integrated_before_the_push(project: _Project) -> None:
    _edit(project)
    tip = project.commit(project.run, "work.txt", "landed\n")
    blocked = project.land(remote=False).last_reason
    assert blocked is not None
    project.someone_pushes("theirs.txt")
    asked: list[str] = []

    def integrate(remote_target: str, _tip: str) -> str:
        asked.append(remote_target)
        project.git(project.run, "rebase", "-q", remote_target)
        return project.git(project.run, "rev-parse", "HEAD")

    landed = land_past_checkout(project.config(), project.run, "main", tip, blocked, integrate)

    assert asked == ["refs/remotes/origin/main"]
    assert landed == LandedPastCheckout(project.on_origin(), "origin", pushed=True)


def test_an_unreachable_origin_never_counts_as_landed(project: _Project) -> None:
    _edit(project)
    tip = project.commit(project.run, "work.txt", "landed\n")
    project.git(project.run, "update-ref", "refs/remotes/origin/main", tip)
    project.origin.rename(project.base / "gone.git")

    assert not project.land().fast_forwarded
    assert read_record(project.run) is not None


@pytest.mark.parametrize("remote", [True, False])
def test_without_a_remote_the_landing_waits_as_before(
    project: _Project, warnings: list[str], remote: bool
) -> None:
    _edit(project)
    if remote:
        project.git(project.main, "remote", "remove", "origin")
    before = project.on_origin()
    project.commit(project.run, "work.txt", "landed\n")

    landed = project.land(remote=remote)

    assert not landed.fast_forwarded
    assert "refused merge --ff-only" in (landed.last_reason or "")
    assert project.on_origin() == before
    assert not [line for line in warnings if "are not pushed to origin" in line]


def test_own_commits_on_the_blocked_local_branch_are_kept_and_published(project: _Project) -> None:
    _edit(project)
    (project.main / "own.txt").write_text("own\n", encoding="utf-8")
    project.git(project.main, "add", "own.txt")
    project.git(project.main, "commit", "-qm", "own work")
    project.someone_pushes("theirs.txt")
    project.commit(project.run, "work.txt", "landed\n")

    assert project.land().fast_forwarded

    assert read_record(project.run) is None
    assert project.git(project.main, "show", "main:own.txt") == "own"
    assert (project.main / "work.txt").read_text(encoding="utf-8") == "mine\n"
    published = project.git(project.origin, "ls-tree", "--name-only", "main").split()
    assert published == ["base.txt", "own.txt", "theirs.txt", "work.txt"]


def test_a_commit_that_only_the_local_branch_has_is_never_left_behind(project: _Project) -> None:
    _edit(project)
    (project.main / "base.txt").write_text("own version\n", encoding="utf-8")
    project.git(project.main, "commit", "-qm", "own work", "--", "base.txt")
    own = project.git(project.main, "rev-parse", "main")
    other = project.base / "other"
    project.someone_pushes("theirs.txt")
    project.commit(other, "base.txt", "their version\n")
    project.git(other, "push", "-q")
    theirs = project.on_origin()
    project.commit(project.run, "work.txt", "landed\n")

    project.land()

    assert project.git(project.main, "rev-parse", "main") == own
    assert project.on_origin() == theirs
    assert (project.main / "work.txt").read_text(encoding="utf-8") == "mine\n"


def _saved(project: _Project) -> list[Path]:
    return sorted((project.main / ".git").glob("ralph-saved-files/*"))


@pytest.mark.parametrize("obstacle", ["edited", "staged", "untracked", "folder"])
def test_a_refused_update_leaves_no_copy_of_an_ignored_file(
    project: _Project, warnings: list[str], obstacle: str
) -> None:
    (project.main / ".git" / "info" / "exclude").write_text("dev.db\n", encoding="utf-8")
    data = project.main / "dev.db"
    if obstacle == "untracked":
        (project.main / "work.txt").write_text("mine\n", encoding="utf-8")
    elif obstacle == "folder":
        (project.main / "work.txt").mkdir()
        (project.main / "work.txt" / "inside").write_text("mine\n", encoding="utf-8")
    else:
        (project.main / "base.txt").write_text("mine\n", encoding="utf-8")
    if obstacle == "staged":
        project.git(project.main, "add", "base.txt")
    project.commit(project.run, "base.txt", "landed\n")
    project.commit(project.run, "work.txt", "landed\n")
    tip = project.commit(project.run, "dev.db", "landed\n")
    data.write_text("0\n", encoding="utf-8")
    assert project.land().fast_forwarded
    for number in range(1, 6):
        data.write_text(f"{number}\n", encoding="utf-8")
        _ticks(project, 1)

    assert _saved(project) == []
    assert data.read_text(encoding="utf-8") == "5\n"
    assert not [line for line in warnings if "that git does not track are replaced" in line]

    project.git(project.main, "reset", "-q")
    project.git(project.main, "checkout", "-q", "--", "base.txt")
    if obstacle in {"untracked", "folder"}:
        (project.main / "work.txt").rename(project.base / "moved")
    _ticks(project, 1)
    assert project.git(project.main, "rev-parse", "main") == tip
    (kept,) = _saved(project)
    assert (kept / "dev.db").read_text(encoding="utf-8") == "5\n"
    assert len([line for line in warnings if "that git does not track are replaced" in line]) == 1


def test_a_blocked_checkout_is_named_in_one_line(project: _Project, warnings: list[str]) -> None:
    _edit(project)
    project.commit(project.run, "work.txt", "landed\n")

    project.land()
    _ticks(project, 4)
    project.land()

    (told,) = warnings
    assert "are pushed to origin/main" in told


def test_a_checkout_that_blocks_the_commits_of_others_is_named_once(
    project: _Project, warnings: list[str]
) -> None:
    _edit(project)
    project.someone_pushes("work.txt")

    _ticks(project, 4)

    (told,) = [line for line in warnings if str(project.main) in line]
    assert "could not be updated" in told
    assert not [line for line in warnings if "git-merge-ff-only" in line]


def test_a_stale_note_about_origin_never_counts_as_landed(project: _Project) -> None:
    _edit(project)
    tip = project.commit(project.run, "work.txt", "landed\n")
    nowhere = "+refs/heads/none:refs/remotes/origin/none"
    project.git(project.main, "config", "remote.origin.fetch", nowhere)
    project.git(project.main, "update-ref", "refs/remotes/origin/main", tip)

    assert project.land().fast_forwarded

    assert project.on_origin() == tip


@pytest.mark.parametrize("ticks", [0, 2])
def test_a_push_past_newer_commits_reads_as_a_success(
    project: _Project, warnings: list[str], ticks: int
) -> None:
    (project.main / "base.txt").write_text("mine\n", encoding="utf-8")
    project.someone_pushes("base.txt")
    _ticks(project, ticks)
    project.commit(project.run, "work.txt", "landed\n")

    landed = project.land()

    assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")
    assert landed.fast_forwarded
    assert landed.last_reason is None
    assert landed.last_remote_sync == REMOTE_PUSHED
    told = [line for line in warnings if "This run's commits are pushed to origin/main" in line]
    assert len(told) == 1
    _ticks(project, 2)
    project.land()
    assert len([line for line in warnings if str(project.main) in line]) == (2 if ticks else 1)


def test_a_landing_with_nothing_to_push_keeps_what_the_remote_check_found(
    project: _Project,
) -> None:
    project.someone_pushes("theirs.txt")

    landed = project.land()

    assert landed.last_outcome != REMOTE_PUSHED
    assert (landed.last_remote, landed.last_remote_sync) == ("origin", REMOTE_ALREADY_CURRENT)
