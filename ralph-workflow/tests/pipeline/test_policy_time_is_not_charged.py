from __future__ import annotations

import functools
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.cli.commands import run as run_command
from ralph.config.general_config import GeneralConfig
from ralph.config.models import UnifiedConfig
from ralph.phases.commit_review import CommitReviewRejected
from ralph.pipeline import checkpoint
from ralph.pipeline.agent_chain_state import AgentChainState
from ralph.pipeline.effects import FanOutEffect, InvokeAgentEffect
from ralph.pipeline.proposal_author import with_proposal_author
from ralph.pipeline.reducer import reduce
from ralph.pipeline.state import PipelineState
from ralph.pipeline.uncharged_time import UnchargedTime
from ralph.policy.loader import load_policy
from ralph.project_policy import cli_integration
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from ralph.policy.models import PolicyBundle

_DEFAULTS_DIR = Path(__file__).resolve().parents[2] / "ralph" / "policy" / "defaults"
_FOUR_HOURS = 14_400.0
_AGENT_CHAINS = {
    "planning": ["claude"],
    "development": ["claude", "opencode"],
    "analysis": ["claude"],
    "review": ["claude"],
    "fix": ["claude"],
    "commit": ["claude"],
}

_AGENT_DRAINS = {
    "planning": "planning",
    "planning_analysis": "analysis",
    "development": "development",
    "development_analysis": "analysis",
    "development_commit": "commit",
    "development_commit_review": "commit",
    "commit": "commit",
    "review": "review",
    "review_analysis": "analysis",
    "review_commit": "commit",
    "fix": "fix",
}


@functools.cache
def _bundle() -> PolicyBundle:
    return load_policy(_DEFAULTS_DIR)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / ".agent").mkdir()
    return tmp_path


def _running_since(epoch: float) -> PipelineState:
    return PipelineState(
        phase="development",
        policy_format_version=2,
        cycle_timebox_active=True,
        cycle_timebox_started_at_epoch=epoch,
        dev_timebox_active=True,
        dev_timebox_started_at_epoch=epoch + 100.0,
    )


def _config() -> UnifiedConfig:
    return UnifiedConfig(
        general=GeneralConfig(auto_integrate_enabled=False),
        agent_chains=dict(_AGENT_CHAINS),
        agent_drains=dict(_AGENT_DRAINS),
    )


def _origins(state: PipelineState | None) -> tuple[float | None, float | None]:
    assert state is not None
    return state.cycle_timebox_started_at_epoch, state.dev_timebox_started_at_epoch


def _saved(root: Path) -> PipelineState | None:
    return checkpoint.load(checkpoint.run_state_path(root))


def test_policy_remediation_on_a_resume_is_not_charged_but_the_pause_is(root: Path) -> None:
    clock = [5000.0]
    with UnchargedTime(_running_since(1000.0), root, wall_time=lambda: clock[0]) as uncharged:
        clock[0] += _FOUR_HOURS

    assert _origins(uncharged.state) == (1000.0 + _FOUR_HOURS, 1100.0 + _FOUR_HOURS)
    assert _saved(root) == uncharged.state


def test_remediation_stopped_by_the_operator_is_not_charged_either(root: Path) -> None:
    clock = [5000.0]
    with (
        pytest.raises(KeyboardInterrupt),
        UnchargedTime(_running_since(1000.0), root, wall_time=lambda: clock[0]),
    ):
        clock[0] += 900.0
        raise KeyboardInterrupt

    assert _origins(_saved(root)) == (1900.0, 2000.0)


class _Minutes:
    def __init__(self, clock: list[float], minutes: int) -> None:
        self._clock = clock
        self._left = minutes
        self.over = threading.Event()

    def wait(self, seconds: float) -> bool:
        if self._left == 0:
            self.over.set()
            return True
        self._left -= 1
        self._clock[0] += seconds
        return False


def _checkpoint_of_a_run_killed_after(
    minutes: int, state: PipelineState, root: Path, clock: list[float]
) -> PipelineState:
    passing = _Minutes(clock, minutes)
    with UnchargedTime(state, root, wall_time=lambda: clock[0], wait=passing.wait):
        assert passing.over.wait(5.0)
        left_behind = _saved(root)
    assert left_behind is not None
    return left_behind


def test_a_run_killed_during_remediation_keeps_the_credit(root: Path) -> None:
    clock = [1600.0]

    left_behind = _checkpoint_of_a_run_killed_after(25, _running_since(1000.0), root, clock)

    assert _origins(left_behind) == (2500.0, 2600.0)
    assert clock[0] - 2500.0 == 600.0


def test_two_kills_in_a_row_count_each_remediation_once_and_charge_the_pause(root: Path) -> None:
    clock = [1600.0]
    first = _checkpoint_of_a_run_killed_after(10, _running_since(1000.0), root, clock)
    clock[0] += 500.0
    second = _checkpoint_of_a_run_killed_after(5, first, root, clock)

    assert _origins(second) == (1900.0, 2000.0)
    assert clock[0] - 1900.0 == 600.0 + 500.0


def test_the_credit_at_the_end_is_not_added_to_the_one_saved_before(root: Path) -> None:
    clock = [1600.0]
    passing = _Minutes(clock, 3)
    with UnchargedTime(
        _running_since(1000.0), root, wall_time=lambda: clock[0], wait=passing.wait
    ) as uncharged:
        assert passing.over.wait(5.0)
        clock[0] += 20.0

    assert _origins(uncharged.state) == (1200.0, 1300.0)
    assert _saved(root) == uncharged.state


@pytest.mark.parametrize("state", [None, PipelineState(phase="planning")])
def test_a_run_without_a_running_timebox_is_left_alone(
    root: Path, state: PipelineState | None
) -> None:
    clock = [5000.0]
    with UnchargedTime(state, root, wall_time=lambda: clock[0]) as uncharged:
        clock[0] += 900.0

    assert uncharged.state is state
    assert _saved(root) is None


def test_the_command_line_hands_the_pipeline_the_later_start(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "PROMPT.md").write_text("# Goal\n\nResume.\n", encoding="utf-8")
    received: list[PipelineState | None] = []

    def pipeline(_config: UnifiedConfig, initial_state: PipelineState | None = None) -> int:
        received.append(initial_state)
        return 0

    monkeypatch.setattr(run_command, "resolve_workspace_scope", lambda: WorkspaceScope(root))
    monkeypatch.setattr(run_command, "load_config", lambda *_args, **_kwargs: _config())
    monkeypatch.setattr(checkpoint, "load_for_resume", lambda _root: _running_since(1000.0))
    monkeypatch.setattr(cli_integration, "run_project_policy_readiness", lambda **_kwargs: 0)
    monkeypatch.setattr(run_command.state, "run_func", pipeline)

    assert run_command.run_pipeline(resume=True) == 0

    cycle, development = _origins(received[0])
    assert cycle is not None
    assert cycle > 1000.0
    assert development is not None
    assert development > 1100.0


@pytest.mark.parametrize("author", [None, "opencode/minimax/MiniMax-M3"])
def test_only_an_agent_that_wrote_the_proposal_pays_for_its_rejection(author: str | None) -> None:
    head = "opencode/minimax/MiniMax-M3"
    controller = RecoveryController(options=RecoveryControllerOptions(cycle_cap=10))
    state = PipelineState(
        phase="development_commit_review",
        proposal_author=author,
        phase_chains={"development": AgentChainState(agents=[head, "claude"])},
    )

    rejected, _effects = reduce(
        state,
        CommitReviewRejected(reason="secret", ref="refs/ralph/proposals/r/1", hard=True),
        _bundle().pipeline,
        recovery=controller,
    )

    assert controller.agents_now_available("development", [head]) == (
        [head] if author is None else []
    )
    assert rejected.proposal_author is None


@pytest.mark.parametrize(
    ("effect", "author"),
    [
        (InvokeAgentEffect(agent_name="claude", phase="development", prompt_file="p"), "claude"),
        (InvokeAgentEffect(agent_name="claude", phase="planning", prompt_file="p"), None),
        (FanOutEffect(work_units=(), max_workers=2, phase="development"), "opencode"),
    ],
)
def test_the_agent_that_runs_development_is_the_author(
    effect: InvokeAgentEffect | FanOutEffect, author: str | None
) -> None:
    state = PipelineState(
        phase=effect.phase,
        phase_chains={"development": AgentChainState(agents=["opencode", "claude"])},
    )

    assert with_proposal_author(state, effect, _bundle().pipeline).proposal_author == author
