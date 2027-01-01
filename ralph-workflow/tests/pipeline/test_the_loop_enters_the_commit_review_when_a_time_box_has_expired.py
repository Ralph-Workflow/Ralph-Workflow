from __future__ import annotations

import dataclasses
import io
import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from rich.console import Console

from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.phases.commit_review import CommitReviewApproved
from ralph.pipeline.phase_transition import record_phase_transition_metadata
from ralph.pipeline.run_loop import LoopContext, execute_with_cleanup
from ralph.pipeline.state import AgentChainState, PipelineState
from ralph.policy.loader import load_policy
from ralph.prompts.last_cycle import record_round_started, round_is_open, round_was_cut
from ralph.recovery.connectivity import ConnectivityState
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.storage_pressure import GIB, StorageGuard
from ralph.recovery.unavailability_reason import UnavailabilityReason
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Callable

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_run_whose_git_was_lost_before_the_first_step_starts_no_agent": (
        "the same words are expected, but read without the prefix of each wrapped line, because "
        "the place of a line break depends on the length of the temp path"
    ),
}

_POLICY = load_policy(Path(__file__).parents[2] / "ralph" / "policy" / "defaults")
_REVIEW = "development_commit_review"
_RUN = "run-1"


class _Online:
    current_state = ConnectivityState.ONLINE


class _Disk:
    free = 50 * GIB

    def free_bytes(self, _path: Path) -> int:
        return self.free


class _Run:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.monkeypatch = monkeypatch
        self.out = io.StringIO()
        console = Console(file=self.out, force_terminal=False, width=200, color_system=None)
        self.context = make_display_context(console=console, env={})
        self.display = ParallelDisplay(self.context, workspace_root=root)
        self.clock = FakeClock(start=0.0)
        self.controller = RecoveryController(
            options=RecoveryControllerOptions(cycle_cap=10, clock=self.clock)
        )
        self.disk = _Disk()
        self.steps: list[PipelineState] = []
        self.slept: list[float] = []

    def _wait(self, _seconds: float) -> None:
        self.disk.free = 50 * GIB

    def start(
        self,
        step: object,
        *,
        elapsed: float = 5015.0,
        stopped_at: Callable[[PipelineState], PipelineState] = lambda state: state,
    ) -> int:
        def run_step(**kwargs: object) -> PipelineState | int:
            state = kwargs["state"]
            assert isinstance(state, PipelineState)
            self.steps.append(state)
            assert callable(step)
            result = step(state)
            assert isinstance(result, PipelineState | int)
            return result

        self.monkeypatch.setattr("ralph.pipeline.runner.run_pipeline_step", run_step)
        deps = dataclasses.replace(
            make_test_pipeline_deps(display_context=self.context),
            monotonic=lambda: 10.0,
            wall_time=lambda: 1000.0 + elapsed,
        )
        loop_ctx = LoopContext(
            policy_bundle=_POLICY,
            workspace_scope=WorkspaceScope(root=self.root),
            config=UnifiedConfig(),
            active_display=self.display,
            display_context=self.context,
            effective_verbosity=Verbosity.NORMAL,
            registry=type("_Registry", (), {})(),
            effective_pipeline_subscriber=None,
            controller=self.controller,
            config_path=None,
            cli_overrides={},
            monitor_stop=None,
            connectivity_monitor=_Online(),
            sleep=self.slept.append,
            is_quiet=False,
            snapshot_registry=None,
            pipeline_deps=deps,
            process_teardown=lambda: None,
            storage_guard=StorageGuard(
                (self.root,),
                disk_free=self.disk.free_bytes,
                volume_of=lambda _path: "one",
                wait=self._wait,
                clock=FakeClock(),
            ),
        )
        state = PipelineState(
            phase="development",
            run_id=_RUN,
            phase_chains={
                phase: AgentChainState(agents=[agent])
                for phase, agent in (("development", "dev/one"), (_REVIEW, "review/one"))
            },
            dev_timebox_active=True,
            dev_timebox_started_at_epoch=1000.0,
        )
        saved = stopped_at(state).model_dump_json()
        return execute_with_cleanup(
            PipelineState.model_validate_json(saved),
            loop_ctx,
            "development",
            lambda: None,
            lambda: None,
            lambda: None,
        )

    def a_developer_has_started(self) -> None:
        record_round_started(FsWorkspace(self.root), run=_RUN)

    def shown(self) -> tuple[str, str | None]:
        model = self.display.status_bar.last_model
        assert model is not None
        return model.phase_label, model.agent_name

    def closes(self) -> list[str]:
        return [
            line
            for line in self.out.getvalue().splitlines()
            if "[phase-close]" in line and "phase=" in line
        ]

    def said(self) -> str:
        unwrapped = re.sub(r"(?m)^\S+ \[output\]\[run\] ", "", self.out.getvalue())
        return " ".join(unwrapped.split())


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Run:
    return _Run(tmp_path, monkeypatch)


def test_the_bar_shows_the_review_and_no_agent_before_one_has_started(run: _Run) -> None:
    seen: list[tuple[str, str | None]] = []

    def step(_state: PipelineState) -> int:
        seen.append(run.shown())
        return 0

    run.start(step)

    assert seen == [("Development Commit Review", None)]


def test_an_approved_review_is_closed_as_the_review_with_its_own_outcome(run: _Run) -> None:
    def step(state: PipelineState) -> PipelineState | int:
        if len(run.steps) > 1:
            return 0
        after = state.copy_with(phase="development_commit")
        record_phase_transition_metadata(
            run.display, state, CommitReviewApproved(tree_sha="abc"), after, _POLICY.pipeline
        )
        return after

    run.start(step)

    development, review = run.closes()[:2]
    assert "phase=development " in development
    assert "exit=time limit reached, no result" in development
    assert f"phase={_REVIEW} " in review
    assert "exit=completed" in review


def test_low_disk_space_during_the_review_does_not_count_against_its_agent(run: _Run) -> None:
    def step(_state: PipelineState) -> int:
        if len(run.steps) > 1:
            return 0
        run.disk.free = 0
        run.controller.record_attempt(_REVIEW, "review/one")
        run.controller.mark_agent_unavailable(
            _REVIEW, "review/one", reason=UnavailabilityReason.DEAD_AGENT_NO_PROGRESS
        )
        return 7

    run.start(step)

    assert run.controller.agent_eligibility(_REVIEW, "review/one").is_eligible
    assert run.controller.attempt_count(_REVIEW, "review/one") == 0


def test_an_interrupt_during_the_review_does_not_resume_in_development(
    run: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved: list[PipelineState] = []
    monkeypatch.setattr(
        "ralph.pipeline.runner.save_checkpoint_or_log",
        lambda state, **_kwargs: saved.append(state),
    )
    monkeypatch.setattr("ralph.pipeline.runner.handle_keyboard_interrupt", lambda _stop: None)

    def step(_state: PipelineState) -> int:
        raise KeyboardInterrupt

    run.start(step)

    assert [state.phase for state in saved] == [_REVIEW]
    assert saved[0].interrupted_by_user


def test_development_with_time_left_still_runs(run: _Run) -> None:
    run.start(lambda _state: 0, elapsed=60.0)

    assert [state.phase for state in run.steps] == ["development"]
    assert run.shown()[0] == "Development"


def test_a_round_that_ran_out_of_time_between_two_attempts_is_recorded_as_cut(run: _Run) -> None:
    run.a_developer_has_started()

    run.start(lambda _state: 0)

    assert round_was_cut(FsWorkspace(run.root))


def test_time_that_ran_out_before_a_developer_started_cuts_no_round(run: _Run) -> None:
    run.start(lambda _state: 0)

    assert [state.phase for state in run.steps] == [_REVIEW]
    assert not round_was_cut(FsWorkspace(run.root))


@pytest.mark.parametrize("before", ["development", _POLICY.pipeline.recovery.failed_route])
@pytest.mark.parametrize("started", [True, False])
def test_a_round_that_the_limit_of_the_cycle_ended_is_recorded_as_cut(
    run: _Run, before: str, *, started: bool
) -> None:
    timebox = _POLICY.pipeline.cycle_timebox
    assert timebox is not None
    if started:
        run.a_developer_has_started()

    def step(state: PipelineState) -> PipelineState | int:
        if len(run.steps) > 1:
            return 0
        return state.copy_with(phase=timebox.finalization_target, cycle_timebox_redirects=1)

    run.start(step, elapsed=60.0, stopped_at=lambda state: state.copy_with(phase=before))

    assert round_was_cut(FsWorkspace(run.root)) is started


@pytest.mark.parametrize(
    ("after", "still_open"),
    [("development_analysis", False), (_POLICY.pipeline.recovery.failed_route, True)],
)
def test_a_round_that_ended_in_order_can_no_longer_be_cut(
    run: _Run, after: str, *, still_open: bool
) -> None:
    run.a_developer_has_started()

    def step(state: PipelineState) -> PipelineState | int:
        return 0 if len(run.steps) > 1 else state.copy_with(phase=after)

    run.start(step, elapsed=60.0)

    assert round_is_open(FsWorkspace(run.root), run=run.steps[0].run_id) is still_open


@pytest.mark.parametrize(
    ("before", "reason", "cut"),
    [
        ("development", "limit reached", True),
        (_POLICY.pipeline.recovery.failed_route, "limit reached", True),
        ("development", None, False),
        ("development_analysis", "limit reached", False),
        (_REVIEW, "limit reached", False),
    ],
)
def test_only_a_round_that_the_time_limit_ended_is_recorded_as_cut(
    run: _Run, before: str, reason: str | None, *, cut: bool
) -> None:
    def step(state: PipelineState) -> PipelineState | int:
        if len(run.steps) > 1:
            return 0
        after = "development_commit" if before == _REVIEW else _REVIEW
        return state.copy_with(phase=after, dev_timebox_redirect_reason=reason)

    run.a_developer_has_started()
    run.start(step, elapsed=60.0, stopped_at=lambda state: state.copy_with(phase=before))

    assert round_was_cut(FsWorkspace(run.root)) is cut


def _waiting_for_developers(run: _Run, state: PipelineState) -> PipelineState:
    run.controller.mark_agent_unavailable(
        "development", "dev/one", reason=UnavailabilityReason.OUT_OF_CREDITS
    )
    wait_ms = run.controller.earliest_available_wait_ms("development", ["dev/one"])
    return run.controller.apply_all_agents_unavailable_wait(state, "development", wait_ms=wait_ms)


@pytest.mark.parametrize("all_developers_cooling", [True, False])
def test_a_resumed_review_does_not_sit_out_the_delay_of_the_developers(
    run: _Run, all_developers_cooling: bool
) -> None:
    def stopped_at(state: PipelineState) -> PipelineState:
        if all_developers_cooling:
            return _waiting_for_developers(run, state)
        return state.copy_with(last_retry_delay_ms=30_000)

    run.start(lambda _state: 0, stopped_at=stopped_at)

    assert [state.phase for state in run.steps] == [_REVIEW]
    assert run.slept == []


def test_a_resumed_review_still_waits_for_its_own_agent(run: _Run) -> None:
    def stopped_at(state: PipelineState) -> PipelineState:
        run.controller.mark_agent_unavailable(
            _REVIEW, "review/one", reason=UnavailabilityReason.RETRY_LIMIT
        )
        run.clock.advance(20.0)
        return _waiting_for_developers(run, state)

    run.start(lambda state: state if len(run.steps) == 1 else 0, stopped_at=stopped_at)

    review = run.controller.earliest_available_wait_ms(_REVIEW, ["review/one"])
    developers = run.controller.earliest_available_wait_ms("development", ["dev/one"])
    assert 0 < review < developers
    assert run.steps[0].is_waiting_state
    assert run.slept == [review / 1000]


def _repository(folder: Path) -> Path:
    for part in ("objects", "refs"):
        (folder / ".git" / part).mkdir(parents=True)
    (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return folder / ".git"


def test_a_run_that_loses_its_git_ends_and_says_why(run: _Run) -> None:
    git = _repository(run.root)

    def lose_git(state: PipelineState) -> PipelineState:
        git.rename(run.root / "gone")
        return state

    assert run.start(lose_git, elapsed=1.0) == 1

    assert len(run.steps) == 1
    shown = run.said()
    assert "nothing can be committed any more" in shown
    assert "--resume" in shown


def test_a_run_whose_git_was_lost_before_the_first_step_starts_no_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "run"
    (root / ".agent").mkdir(parents=True)
    (root / ".agent" / "repository-of-the-run").write_text(".", encoding="utf-8")
    _repository(tmp_path)
    run = _Run(root, monkeypatch)

    assert run.start(lambda _state: 0, elapsed=1.0) == 1

    assert run.steps == []
    assert "belongs to the repository in" in run.said()
