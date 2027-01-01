from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from rich.console import Console

from ralph.config.enums import Verbosity
from ralph.display.completion_summary import (
    CompletionSummaryOptions,
    render_completion_summary,
)
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.display.snapshot import SnapshotContext, snapshot_from_state
from ralph.mcp.artifacts.markdown import parse_and_validate
from ralph.mcp.artifacts.markdown.registry import get_spec
from ralph.onboarding import GITHUB_REPO
from ralph.phases.phase_timing_record import PhaseTimingRecord
from ralph.pipeline import run_loop, runner
from ralph.pipeline.effects import ExitSuccessEffect
from ralph.pipeline.run_ending import RunEnding
from ralph.pipeline.run_time_report import render_run_time_report
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.workspace import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.display.snapshot import PipelineSnapshot

_BUNDLE = load_policy(Path(__file__).parent.parent / "ralph" / "policy" / "defaults")
_POLICY = _BUNDLE.pipeline
_ENDING = RunEnding(
    "Pipeline completed with open work: project check red.",
    ("Cycles done: 3 of 3.", "Project check `make verify`: red on this commit, exit 1."),
)


def _display(*, height: int = 40) -> tuple[ParallelDisplay, Console]:
    console = Console(
        record=True, width=200, height=height, force_terminal=False, color_system=None
    )
    return ParallelDisplay(make_display_context(console=console, env={})), console


def _run(monkeypatch: pytest.MonkeyPatch, root: Path, display: ParallelDisplay) -> int:
    monkeypatch.setattr(runner, "resolve_workspace_scope", lambda: WorkspaceScope(root))
    monkeypatch.setattr(runner, "load_policy_or_die", lambda *_a, **_k: _BUNDLE)
    monkeypatch.setattr(
        runner, "call_determine_effect_from_policy", lambda *_a, **_k: ExitSuccessEffect()
    )
    monkeypatch.setattr(run_loop, "ending_of_run", lambda *_a, **_k: _ENDING)
    monitor = MagicMock()
    monitor.current_state = "unknown"
    return run_loop.run(
        MagicMock(),
        initial_state=PipelineState(phase="development_final_commit"),
        display=display,
        verbosity=Verbosity.NORMAL,
        connectivity_monitor=monitor,
    )


def test_a_run_ends_with_what_is_open_and_asks_for_a_star_once_at_the_very_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    display, console = _display()

    exit_code = _run(monkeypatch, tmp_path, display)

    shown = console.export_text()
    assert exit_code == 0
    assert "completed successfully" not in shown
    assert all(line in shown for line in _ENDING.lines)
    assert shown.count("star the repo") == 1
    assert GITHUB_REPO in shown.rstrip().splitlines()[-1]
    activity = [line for line in shown.splitlines() if "last_activity" in line]
    assert not [line for line in activity if "star" in line.split() or _ENDING.headline in line]


def test_a_display_made_before_the_policy_was_read_learns_it_for_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    display, _console = _display()

    _run(monkeypatch, tmp_path, display)

    assert display.subscriber.pipeline_policy is _POLICY


def _ending_of(*phases: str) -> str:
    display, _console = _display()
    display.subscriber.use_policy(_POLICY)
    state = PipelineState(phase=phases[0])
    for phase in phases:
        state = state.copy_with(phase=phase)
        display.subscriber.notify(state)
    snapshot = display.subscriber.build_snapshot(state)
    assert snapshot is not None
    return render_completion_summary(snapshot).plain


def test_a_completed_run_is_completed_everywhere_in_the_report() -> None:
    assert "Exit: completed" in _ending_of("development_final_commit", "complete")


@pytest.mark.parametrize(
    ("before", "after", "word"),
    [
        ("planning_analysis", "development", "proceed"),
        ("planning_analysis", "planning", "revise"),
        ("development_analysis", "development_final_commit_review", "proceed"),
        ("development_analysis", "development", "revise"),
        ("development_analysis", "failed_terminal", "revise"),
    ],
)
def test_an_analysis_counts_as_passed_when_the_policy_moves_on(
    before: str, after: str, word: str
) -> None:
    title = before.replace("_", " ").title()

    assert f"{title}: {word} — -> {after}" in _ending_of(before, after)


def _render_constrained(options: CompletionSummaryOptions) -> str:
    display, console = _display(height=12)
    display.emit_completion_summary_panel(_snapshot(), options=options)
    return console.export_text()


def _render_full(options: CompletionSummaryOptions) -> str:
    display, console = _display()
    display.emit_completion_summary_panel(_snapshot(), options=options)
    return console.export_text()


def _render_plain(options: CompletionSummaryOptions) -> str:
    return render_completion_summary(_snapshot(), options=options).plain


def _snapshot() -> PipelineSnapshot:
    state = PipelineState(phase="complete", push_count=29)
    context = SnapshotContext(
        pipeline_policy=_POLICY,
    )
    return snapshot_from_state(state, context)


@pytest.mark.parametrize("render", [_render_constrained, _render_full, _render_plain])
def test_every_form_of_the_summary_starts_with_how_the_run_ended(
    render: Callable[[CompletionSummaryOptions], str],
) -> None:
    shown = render(CompletionSummaryOptions(ending=_ENDING.lines, elapsed_seconds=5.0))

    positions = [shown.index(line) for line in _ENDING.lines]
    assert positions == sorted(positions)
    assert positions[-1] < shown.index("agent_calls=")


@pytest.mark.parametrize("render", [_render_full, _render_plain])
def test_every_number_says_since_when_it_counts(
    render: Callable[[CompletionSummaryOptions], str],
) -> None:
    lines = render(CompletionSummaryOptions(elapsed_seconds=5.0, tool_call_count=7)).splitlines()

    assert all("since the run began" in line for line in lines if "agent_calls=" in line)
    assert all("since the run began" in line for line in lines if "pushes=29" in line)
    assert all("since the last start" in line for line in lines if "tool_calls=" in line)
    assert all("since the last start" in line for line in lines if "lapsed" in line)


def test_the_run_end_lines_say_since_when_they_count() -> None:
    display, console = _display()

    display.emit_run_end(phase="complete", total_agent_calls=133)

    lines = console.export_text().splitlines()
    calls = next(line for line in lines if "agent_calls=133" in line)
    tools = next(line for line in lines if "tool_calls=" in line)
    elapsed = next(line for line in lines if "elapsed=" in line)
    assert calls != tools
    assert "since the run began" in calls
    assert "since the last start" in tools
    assert "since the last start" in elapsed


def test_the_run_time_report_carries_the_ending_and_stays_within_its_size() -> None:
    long_fact = "Project check `make verify`: red on this commit. " + "x" * 400
    ending = (*_ENDING.lines, long_fact, "To go on, run `ralph`.")

    report = render_run_time_report(
        state=PipelineState(phase="complete"),
        outcome="completed",
        elapsed_seconds=8381.2,
        getenv=lambda _name: None,
        ending=ending,
    )

    _, diagnostics = parse_and_validate(report, get_spec("run_time_report"))
    assert not [found for found in diagnostics if found.severity == "error"]
    assert len(report) <= 1_600
    assert "## Ending\n- [E-1] Pipeline completed with open work: project check red.\n" in report
    assert "- [E-5] To go on, run `ralph`." in report


def _timing(phase: str) -> PhaseTimingRecord:
    return PhaseTimingRecord(
        phase=phase, iteration=0, started_at=0.0, elapsed=timedelta(seconds=9), elapsed_seconds=9
    )


def test_the_run_time_report_gives_up_phases_before_the_ending() -> None:
    state = PipelineState(phase="complete")
    for number in range(6):
        state = state.with_phase_timing(_timing(f"phase_{number}_{'n' * 60}"))

    report = render_run_time_report(
        state=state,
        outcome="completed",
        elapsed_seconds=8381.2,
        getenv=lambda _name: None,
        ending=_ENDING.lines,
    )

    assert len(report) <= 1_600
    assert all(line in report for line in _ENDING.lines)


def test_an_ending_too_long_for_the_report_loses_its_last_lines() -> None:
    report = render_run_time_report(
        state=PipelineState(phase="complete"),
        outcome="completed",
        elapsed_seconds=8381.2,
        getenv=lambda _name: None,
        ending=tuple(f"line {number} {'x' * 190}" for number in range(12)),
    )

    assert len(report) <= 1_600
    assert "- [E-1] line 0 " in report
    assert "line 11 " not in report
