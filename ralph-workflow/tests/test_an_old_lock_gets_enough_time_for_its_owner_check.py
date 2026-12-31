from __future__ import annotations

import os
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from git import Repo
from git.exc import GitCommandError
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git.git_command_queue import is_lease_held
from ralph.git.lock_recovery import (
    lock_has_no_live_holder,
    reap_stale_locks,
    reset_probe_executor,
)
from ralph.git.operations import create_commit, stage_all
from ralph.pipeline import auto_integrate_catchup as catchup
from ralph.pipeline.auto_integrate_recovery import recover_incomplete_integration
from ralph.pipeline.integration_ladder import reap_worktree_stale_locks
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]

_AN_HOUR = 3600.0

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_catch_up_names_the_worktree_whose_lock_it_met": (
        "the catch-up no longer looks at the locks of other worktrees, so it cannot be stopped by "
        "one or name it; test_a_live_git_command_in_another_worktree_does_not_stop_the_catch_up "
        "checks that instead, and test_a_shared_lock_still_stops_the_catch_up keeps the check that "
        "the message names the lock"
    ),
    "test_the_catch_up_gets_past_an_orphaned_lock[worktrees/other/index.lock]": (
        "the lock of another worktree is now ignored and left in place instead of removed; the "
        "same new test checks that the catch-up goes through and the lock stays"
    ),
}


class _SlowScan(Future[str]):
    def __init__(self, seconds: float, verdict: str) -> None:
        super().__init__()
        self._seconds = seconds
        self._verdict = verdict

    def result(self, timeout: float | None = None) -> str:
        if timeout is not None and timeout < self._seconds:
            raise TimeoutError
        return self._verdict


class _BusyHost:
    def __init__(self, seconds: float, verdict: str = "dead") -> None:
        self.seconds = seconds
        self.verdict = verdict
        self.during_the_scan: Callable[[], None] = lambda: None

    def submit(self, _probe: Callable[[], str]) -> _SlowScan:
        self.during_the_scan()
        return _SlowScan(self.seconds, self.verdict)

    def shutdown(self, **_options: bool) -> None:
        return None


@pytest.fixture
def busy_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[_BusyHost]:
    host = _BusyHost(2.0)
    reset_probe_executor()
    monkeypatch.setattr("ralph.git._lock_liveness.ThreadPoolExecutor", lambda **_options: host)
    yield host
    reset_probe_executor()


def _index_lock(root: Path, age: float, name: str = "index.lock") -> Path:
    lock = root / ".git" / name
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("orphan", encoding="utf-8")
    then = time.time() - age
    os.utime(lock, (then, then))
    return lock


@pytest.mark.parametrize(
    ("age", "scan", "verdict"),
    [
        pytest.param(_AN_HOUR, 2.0, "dead", id="old-lock-on-a-busy-host"),
        pytest.param(20.0, 2.0, "unknown", id="young-lock-stays-protected"),
        pytest.param(_AN_HOUR, 60.0, "unknown", id="a-scan-that-never-ends-proves-nothing"),
    ],
)
def test_the_time_for_the_check_follows_the_age_of_the_lock(
    tmp_git_repo: Path, busy_host: _BusyHost, age: float, scan: float, verdict: str
) -> None:
    busy_host.seconds = scan
    lock = _index_lock(tmp_git_repo, age)

    assert lock_has_no_live_holder(lock, lock.parent) == verdict
    assert lock.exists()


def _behind_its_target(root: Path) -> UnifiedConfig:
    with Repo(root) as repo:
        target = repo.active_branch.name
        repo.git.checkout("-b", "feature")
        repo.git.branch("-f", target, repo.git.commit_tree("HEAD^{tree}", "-p", "HEAD", "-m", "x"))
    return UnifiedConfig.model_validate(
        {
            "general": {
                "auto_integrate_enabled": True,
                "auto_integrate_target": target,
                "auto_integrate_remote_enabled": False,
            }
        }
    )


@pytest.mark.parametrize("name", ["index.lock", "refs/heads/feature.lock"])
def test_the_catch_up_gets_past_an_orphaned_lock(
    tmp_git_repo: Path, busy_host: _BusyHost, name: str
) -> None:
    config = _behind_its_target(tmp_git_repo)
    lock = _index_lock(tmp_git_repo, _AN_HOUR, name)

    assert catchup.attempt_catchup_fast_forward(config, tmp_git_repo) == (
        catchup.CATCHUP_FAST_FORWARDED
    )
    assert not lock.exists()


def test_the_catch_up_leaves_a_lock_whose_owner_lives(
    tmp_git_repo: Path, busy_host: _BusyHost
) -> None:
    busy_host.verdict = "live"
    config = _behind_its_target(tmp_git_repo)
    lock = _index_lock(tmp_git_repo, _AN_HOUR)

    outcome = catchup.attempt_catchup_fast_forward(config, tmp_git_repo)

    assert outcome.startswith(catchup.CATCHUP_LOCK_HELD)
    assert lock.exists()


def test_the_integration_ladder_removes_an_orphaned_lock(
    tmp_git_repo: Path, busy_host: _BusyHost
) -> None:
    lock = _index_lock(tmp_git_repo, _AN_HOUR)

    assert reap_worktree_stale_locks(lock.parent, lock.parent) == ("index.lock",)
    assert not lock.exists()


def test_a_commit_gets_past_an_orphaned_lock(tmp_git_repo: Path, busy_host: _BusyHost) -> None:
    (tmp_git_repo / "work.txt").write_text("work\n", encoding="utf-8")
    with Repo(tmp_git_repo) as repo:
        head = repo.head.commit.hexsha
    lock = _index_lock(tmp_git_repo, _AN_HOUR)

    stage_all(tmp_git_repo)
    create_commit(tmp_git_repo, "feat: work", expected_head=head)

    assert not lock.exists()
    with Repo(tmp_git_repo) as repo:
        assert str(repo.head.commit.message).startswith("feat: work")


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(
        lambda message: lines.append(str(message)), level="WARNING", format="{message}"
    )
    yield lines
    logger.remove(sink)


def _catch_up(
    root: Path, config: UnifiedConfig, phases: catchup.AgentPhaseActivity | None = None
) -> str:
    return catchup.attempt_catchup_fast_forward(
        config, root, agent_phases=phases or catchup.AgentPhaseActivity()
    )


def _replace(lock: Path) -> None:
    lock.unlink()
    lock.write_text("new owner", encoding="utf-8")


def _take_over_in_place(lock: Path) -> None:
    before = lock.stat()
    while lock.stat().st_ctime_ns == before.st_ctime_ns:
        os.utime(lock, ns=(before.st_atime_ns, before.st_mtime_ns))


@pytest.mark.parametrize("change", [_replace, _take_over_in_place])
def test_a_lock_that_changed_during_the_check_stays(
    tmp_git_repo: Path, busy_host: _BusyHost, change: Callable[[Path], None]
) -> None:
    config = _behind_its_target(tmp_git_repo)
    lock = _index_lock(tmp_git_repo, _AN_HOUR)
    busy_host.during_the_scan = lambda: change(lock)

    outcome = _catch_up(tmp_git_repo, config)

    assert outcome.startswith(catchup.CATCHUP_LOCK_CHANGED)
    assert lock.exists()


@pytest.mark.parametrize("handed_over", [False, True])
def test_the_start_up_recovery_never_removes_the_lock_of_a_new_owner(
    tmp_git_repo: Path, busy_host: _BusyHost, handed_over: bool
) -> None:
    lock = _index_lock(tmp_git_repo, _AN_HOUR, "refs/heads/other.lock")

    def another_git_takes_the_lock() -> None:
        lock.unlink()
        lock.write_text("new owner", encoding="utf-8")

    if handed_over:
        busy_host.during_the_scan = another_git_takes_the_lock

    recover_incomplete_integration(WorkspaceScope(tmp_git_repo))

    assert lock.exists() is handed_over


def test_an_agent_can_start_while_the_check_runs(tmp_git_repo: Path, busy_host: _BusyHost) -> None:
    config = _behind_its_target(tmp_git_repo)
    _index_lock(tmp_git_repo, _AN_HOUR)
    phases = catchup.AgentPhaseActivity()
    agent_waited: list[bool] = []

    def start_agent(entered: threading.Event) -> None:
        with phases.agent_phase(tmp_git_repo):
            entered.set()

    def scan() -> None:
        entered = threading.Event()
        threading.Thread(target=start_agent, args=(entered,), daemon=True).start()
        agent_waited.append(not entered.wait(timeout=1.0) or is_lease_held(tmp_git_repo))

    busy_host.during_the_scan = scan

    assert _catch_up(tmp_git_repo, config, phases) == catchup.CATCHUP_FAST_FORWARDED
    assert agent_waited
    assert not any(agent_waited)


@pytest.mark.parametrize(
    ("scan", "verdict", "reason", "detail"),
    [
        pytest.param(2.0, "live", catchup.CATCHUP_LOCK_HELD, "lock=index.lock", id="owner-found"),
        pytest.param(
            60.0,
            "dead",
            catchup.CATCHUP_LOCK_TIMEOUT,
            "after 10.0s; lock=index.lock; checked again in 30s",
            id="out-of-time",
        ),
        pytest.param(
            2.0,
            "unknown",
            catchup.CATCHUP_LOCK_UNKNOWN,
            "lock=index.lock; checked again in 30s",
            id="no-answer",
        ),
    ],
)
def test_the_catch_up_says_which_of_the_three_cases_it_is(
    tmp_git_repo: Path, busy_host: _BusyHost, scan: float, verdict: str, reason: str, detail: str
) -> None:
    busy_host.seconds = scan
    busy_host.verdict = verdict
    config = _behind_its_target(tmp_git_repo)
    _index_lock(tmp_git_repo, _AN_HOUR)

    outcome = _catch_up(tmp_git_repo, config)

    assert outcome.startswith(reason)
    assert detail in outcome


@pytest.mark.parametrize(
    ("scan", "verdict", "text"),
    [
        (2.0, "live", "a live process holds it"),
        (60.0, "dead", "ran out of time after 10.0s"),
        (2.0, "unknown", "could not rule out that a process holds it"),
    ],
)
def test_the_lock_cleanup_says_which_of_the_three_cases_it_is(
    tmp_git_repo: Path,
    busy_host: _BusyHost,
    warnings: list[str],
    scan: float,
    verdict: str,
    text: str,
) -> None:
    busy_host.seconds = scan
    busy_host.verdict = verdict
    lock = _index_lock(tmp_git_repo, _AN_HOUR)

    assert reap_stale_locks(lock.parent) == []

    assert len(warnings) == 1
    assert text in warnings[0]


def test_growing_seconds_do_not_repeat_the_warning(warnings: list[str], tmp_path: Path) -> None:
    now = [0.0]
    outcomes = iter(
        f"{catchup.CATCHUP_LOCK_TIMEOUT} after {seconds:.1f}s; lock=index.lock"
        for seconds in (0.5, 0.6, 0.7, 0.8)
    )
    stops = iter((False, False, False, False, True))

    class _Clock:
        def now(self) -> float:
            return now[0]

        def sleep(self, seconds: float) -> None:
            now[0] += seconds

    def wait(_seconds: float) -> bool:
        now[0] += 200.0
        return next(stops)

    catchup.AutoIntegrateCatchupWorker(
        UnifiedConfig(), tmp_path, tick=lambda: next(outcomes), wait=wait, clock=_Clock()
    ).run()

    assert len([line for line in warnings if "tick failed" in line]) == 1
    stalled = [line for line in warnings if "STALLED" in line]
    assert len(stalled) == 1
    assert catchup.CATCHUP_LOCK_TIMEOUT in stalled[0]


def test_a_commit_that_met_an_orphaned_lock_is_tried_again(
    tmp_git_repo: Path, busy_host: _BusyHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _index_lock(tmp_git_repo, _AN_HOUR)
    head = "a" * 40

    def commit(*_a: object, **_k: object) -> SimpleNamespace:
        if lock.exists():
            raise GitCommandError("git commit", 128, f"Unable to create '{lock}': File exists.")
        return SimpleNamespace(hexsha="c" * 40)

    fake_repo = SimpleNamespace(
        index=SimpleNamespace(commit=commit),
        head=SimpleNamespace(commit=SimpleNamespace(hexsha=head)),
        close=lambda: None,
    )
    monkeypatch.setattr("ralph.git.operations.Repo", lambda *_a, **_k: fake_repo)

    result = create_commit(
        tmp_git_repo,
        "feat: work",
        expected_head=head,
        author_name="A",
        author_email="a@example.com",
    )

    assert result.sha == "c" * 40
    assert not lock.exists()


def test_a_live_git_command_in_another_worktree_does_not_stop_the_catch_up(
    tmp_git_repo: Path, busy_host: _BusyHost
) -> None:
    busy_host.verdict = "live"
    config = _behind_its_target(tmp_git_repo)
    lock = _index_lock(tmp_git_repo, _AN_HOUR, "worktrees/other/index.lock")

    assert _catch_up(tmp_git_repo, config) == catchup.CATCHUP_FAST_FORWARDED
    assert lock.exists()


@pytest.mark.parametrize("name", ["index.lock", "worktrees/other/index.lock"])
def test_a_linked_worktree_ignores_the_locks_of_every_other_worktree(
    tmp_git_repo: Path, tmp_path: Path, busy_host: _BusyHost, name: str
) -> None:
    busy_host.verdict = "live"
    linked = tmp_path / "linked"
    with Repo(tmp_git_repo) as repo:
        repo.git.worktree("add", "-b", "linked", str(linked))
    config = _behind_its_target(linked)
    lock = _index_lock(tmp_git_repo, _AN_HOUR, name)

    assert _catch_up(linked, config) == catchup.CATCHUP_FAST_FORWARDED
    assert lock.exists()


def test_a_shared_lock_still_stops_the_catch_up(tmp_git_repo: Path, busy_host: _BusyHost) -> None:
    busy_host.verdict = "live"
    config = _behind_its_target(tmp_git_repo)
    lock = _index_lock(tmp_git_repo, _AN_HOUR, "refs/heads/unrelated.lock")

    outcome = _catch_up(tmp_git_repo, config)

    assert outcome == f"{catchup.CATCHUP_LOCK_HELD}; lock=refs/heads/unrelated.lock"
    assert lock.exists()
