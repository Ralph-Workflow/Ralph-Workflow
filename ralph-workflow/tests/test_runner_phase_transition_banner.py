from __future__ import annotations

import tempfile
import types
from pathlib import Path
from unittest.mock import patch

import pytest
from rich.console import Console

from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.git.commit_result import CommitCreationResult
from ralph.pipeline import runner as runner_module
from ralph.pipeline.effects import CommitEffect
from ralph.pipeline.events import AnalysisDecisionEvent, PipelineEvent
from ralph.pipeline.state import PipelineState
from ralph.pipeline.state import PipelineState as ReviewState
from ralph.policy.loader import load_policy
from ralph.policy.models import (
    BudgetCounterConfig,
    PhaseCommitPolicy,
    PhaseDefinition,
    PhaseTransition,
    PipelinePolicy,
    RecoveryPolicy,
)
from tests._runner_phase_transition_banner_helper__stubdisplay import _StubDisplay

_DEFAULT_POLICY = load_policy(Path(__file__).parent.parent / "ralph" / "policy" / "defaults")
_EXPECTED_ELAPSED_SECONDS = 12.5
RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_emit_phase_transition_skipped_analysis_emits_routing_note": (
        "the test stored the details on a stub display that accepts any attribute, while the "
        "real display refused them; it now records them as the runner does and reads the output "
        "of the real display"
    ),
    "test_emit_phase_transition_shows_skip_and_changes_for_capped_loopback": (
        "the test stored the details on a stub display that accepts any attribute, while the "
        "real display refused them; it now records them as the runner does and reads the output "
        "of the real display"
    ),
    "test_emit_phase_transition_shows_bypass_metadata_without_fake_decision": (
        "the test stored the details on a stub display that accepts any attribute, while the "
        "real display refused them; it now records them as the runner does and reads the output "
        "of the real display"
    ),
}
_STUB_CONTENT_BLOCKS = 5
_STUB_THINKING_BLOCKS = 3
_STUB_TOOL_CALLS = 7
_STUB_ERRORS = 1


def _default_pipeline_policy_with_loop_counter_max(
    counter_name: str, default_max: int
) -> PipelinePolicy:
    loop_counters = dict(_DEFAULT_POLICY.pipeline.loop_counters)
    loop_counters[counter_name] = loop_counters[counter_name].model_copy(
        update={"default_max": default_max}
    )
    return _DEFAULT_POLICY.pipeline.model_copy(update={"loop_counters": loop_counters})


def _real_display_output(
    before: PipelineState,
    event: PipelineEvent | AnalysisDecisionEvent,
    after: PipelineState,
    policy: PipelinePolicy,
) -> str:
    console = Console(record=True, force_terminal=False, width=200, color_system=None)
    display = ParallelDisplay(make_display_context(console=console, env={}))
    display.begin_phase(before.phase)
    runner_module.record_phase_transition_metadata(display, before, event, after, policy)
    runner_module.emit_phase_transition_if_changed(
        display,
        before.phase,
        after,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=policy,
    )
    return console.export_text()


def test_emit_phase_transition_populates_close_banner_exit_trigger() -> None:
    display = _StubDisplay()
    state = PipelineState(
        phase="planning_analysis",
        previous_phase="planning",
        budget_caps={"iteration": 1},
    )

    result = runner_module.emit_phase_transition_if_changed(
        display,
        "planning",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=_DEFAULT_POLICY.pipeline,
    )

    assert result == "planning_analysis"
    exit_model = display._last_exit_model
    assert exit_model is not None
    assert exit_model.elapsed_seconds == _EXPECTED_ELAPSED_SECONDS
    assert exit_model.exit_trigger == "completed"


def test_emit_phase_transition_populates_last_failure_category_from_state() -> None:
    display = _StubDisplay()
    state = PipelineState(
        phase="planning_analysis",
        previous_phase="planning",
        budget_caps={"iteration": 1},
        last_failure_category="timeout",
    )

    runner_module.emit_phase_transition_if_changed(
        display,
        "planning",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=_DEFAULT_POLICY.pipeline,
    )

    exit_model = display._last_exit_model
    assert exit_model is not None
    assert exit_model.last_failure_category == "timeout"


def test_emit_phase_transition_populates_waiting_status_from_subscriber() -> None:
    display = _StubDisplay()
    state = PipelineState(
        phase="planning_analysis",
        previous_phase="planning",
        budget_caps={"iteration": 1},
    )

    runner_module.emit_phase_transition_if_changed(
        display,
        "planning",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=_DEFAULT_POLICY.pipeline,
    )

    exit_model = display._last_exit_model
    assert exit_model is not None
    assert exit_model.waiting_status_line is None


def test_emit_phase_transition_populates_activity_counters_from_display() -> None:
    display = _StubDisplay()
    state = PipelineState(
        phase="planning_analysis",
        previous_phase="planning",
        budget_caps={"iteration": 1},
    )

    result = runner_module.emit_phase_transition_if_changed(
        display,
        "planning",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=_DEFAULT_POLICY.pipeline,
    )

    assert result == "planning_analysis"
    exit_model = display._last_exit_model
    assert exit_model is not None
    assert exit_model.content_blocks == _STUB_CONTENT_BLOCKS
    assert exit_model.thinking_blocks == _STUB_THINKING_BLOCKS
    assert exit_model.tool_calls == _STUB_TOOL_CALLS
    assert exit_model.errors == _STUB_ERRORS


def test_emit_phase_transition_propagates_artifact_outcome_from_display() -> None:
    display = _StubDisplay()
    display._last_phase_artifact_outcome = "plan: 3 step(s), 2 risk(s)"
    state = PipelineState(
        phase="planning_analysis",
        previous_phase="planning",
        budget_caps={"iteration": 1},
    )

    runner_module.emit_phase_transition_if_changed(
        display,
        "planning",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=_DEFAULT_POLICY.pipeline,
    )

    exit_model = display._last_exit_model
    assert exit_model is not None
    assert exit_model.artifact_outcome == "plan: 3 step(s), 2 risk(s)"


def test_emit_phase_transition_uses_produced_exit_trigger_when_artifact_present() -> None:
    display = _StubDisplay()
    display._last_phase_artifact_outcome = "plan: 5 step(s), 2 risk(s)"
    state = PipelineState(
        phase="planning_analysis",
        previous_phase="planning",
        budget_caps={"iteration": 1},
    )

    runner_module.emit_phase_transition_if_changed(
        display,
        "planning",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=_DEFAULT_POLICY.pipeline,
    )

    exit_model = display._last_exit_model
    assert exit_model is not None
    assert exit_model.artifact_outcome == "plan: 5 step(s), 2 risk(s)"
    assert exit_model.exit_trigger == "produced"


def test_emit_phase_transition_uses_completed_exit_trigger_without_artifact() -> None:
    display = _StubDisplay()
    state = PipelineState(
        phase="planning_analysis",
        previous_phase="planning",
        budget_caps={"iteration": 1},
    )

    runner_module.emit_phase_transition_if_changed(
        display,
        "planning",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=_DEFAULT_POLICY.pipeline,
    )

    exit_model = display._last_exit_model
    assert exit_model is not None
    assert exit_model.exit_trigger == "completed"


def test_execute_commit_effect_records_sha_artifact_outcome(tmp_path: Path) -> None:

    recorded: dict[str, str] = {}

    def _capture_outcome(outcome: str) -> None:
        recorded["outcome"] = outcome

    display = types.SimpleNamespace(
        record_artifact_outcome=_capture_outcome,
    )

    message_path = tmp_path / "commit-message.md"
    message_path.write_text(
        "---\ntype: commit\nsubject: feat: add canonical phase name\n---\n",
        encoding="utf-8",
    )

    effect = CommitEffect(message_file=str(message_path))

    def _fake_create_commit(
        repo_root: str, message: str, *, expected_head: str
    ) -> CommitCreationResult:
        del repo_root, message, expected_head
        return CommitCreationResult.created("abc1234567890")

    def _fake_stage_all(repo_root: str) -> None:
        del repo_root

    with (
        patch("ralph.pipeline.runner.repo_has_commit_work", return_value=True),
        patch("ralph.pipeline.commit_executor.get_head_sha", return_value="head"),
    ):
        runner_module.execute_commit_effect(
            effect,
            _fake_create_commit,
            _fake_stage_all,
            Path("/tmp"),
            display,
            verbosity=runner_module.Verbosity.VERBOSE,
            phase_name="development_commit",
        )

    assert "outcome" in recorded, "record_artifact_outcome was not called"
    assert recorded["outcome"].startswith("sha="), (
        f"Expected sha=<short-sha>, got: {recorded['outcome']}"
    )


def test_execute_commit_effect_records_sha_regardless_of_state() -> None:

    recorded: dict[str, str] = {}

    def _capture_outcome(outcome: str) -> None:
        recorded["outcome"] = outcome

    display = types.SimpleNamespace(
        record_artifact_outcome=_capture_outcome,
    )

    policy = PipelinePolicy(
        entry_phase="development",
        terminal_phase="done",
        phases={
            "development": PhaseDefinition(
                drain="development",
                role="execution",
                transitions=PhaseTransition(on_success="development_commit"),
            ),
            "development_commit": PhaseDefinition(
                drain="development_commit",
                role="commit",
                commit_policy=PhaseCommitPolicy(increments_counter="iteration"),
                transitions=PhaseTransition(on_success="done"),
            ),
            "done": PhaseDefinition(
                drain="development",
                role="terminal",
                terminal_outcome="success",
                transitions=PhaseTransition(on_success="done"),
            ),
            "failed_terminal": PhaseDefinition(
                drain="development",
                role="terminal",
                terminal_outcome="failure",
                transitions=PhaseTransition(on_success="failed_terminal"),
            ),
        },
        budget_counters={"iteration": BudgetCounterConfig(tracks_budget=True, default_max=4)},
        recovery=RecoveryPolicy(failed_route="failed_terminal"),
    )
    state = PipelineState(
        phase="development_commit",
        outer_progress={"iteration": 1},
        budget_caps={"iteration": 4},
    )

    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as f:
        f.write("---\ntype: commit\nsubject: feat: add iteration context\n---\n")
        msg_path = f.name

    effect = CommitEffect(message_file=msg_path)

    def _fake_create_commit(
        repo_root: str, message: str, *, expected_head: str
    ) -> CommitCreationResult:
        del repo_root, message, expected_head
        return CommitCreationResult.created("def4567890ab")

    def _fake_stage_all(repo_root: str) -> None:
        del repo_root

    with (
        patch("ralph.pipeline.runner.repo_has_commit_work", return_value=True),
        patch("ralph.pipeline.commit_executor.get_head_sha", return_value="head"),
    ):
        runner_module.execute_commit_effect(
            effect,
            _fake_create_commit,
            _fake_stage_all,
            Path("/tmp"),
            display,
            verbosity=runner_module.Verbosity.VERBOSE,
            phase_name="development_commit",
            state=state,
            pipeline_policy=policy,
        )

    assert "outcome" in recorded, "record_artifact_outcome was not called"
    assert recorded["outcome"].startswith("sha="), (
        f"Expected sha=<short-sha>, got: {recorded['outcome']}"
    )


def test_emit_phase_transition_shows_rich_transition_banner_for_major_routing() -> None:
    display = _StubDisplay()
    state = PipelineState(
        phase="planning_analysis",
        previous_phase="planning",
        budget_caps={"iteration": 1},
    )

    runner_module.emit_phase_transition_if_changed(
        display,
        "planning",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=_DEFAULT_POLICY.pipeline,
    )

    assert display._phase_close_emitted, "emit_phase_close_from_exit must be called"
    exit_model = display._last_exit_model
    assert exit_model is not None

    output = display._ctx.console.export_text()
    arrow = display._ctx.glyph_for("arrow")
    assert f"Planning {arrow} Planning_Analysis" in output or "Planning Analysis" in output, output


def test_emit_phase_transition_calls_canonical_rich_phase_change_surfaces() -> None:
    display = _StubDisplay()
    state = PipelineState(
        phase="planning_analysis",
        previous_phase="planning",
        budget_caps={"iteration": 1},
    )

    runner_module.emit_phase_transition_if_changed(
        display,
        "planning",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=_DEFAULT_POLICY.pipeline,
    )

    assert display.close_banner_called >= 1, "emit_phase_close_banner must be called"
    assert display.transition_called >= 1, "emit_phase_transition must be called"


def test_emit_phase_transition_skipped_analysis_emits_routing_note() -> None:
    output = _real_display_output(
        PipelineState(
            phase="development_commit",
            loop_iterations={"development_analysis_iteration": 5},
        ),
        PipelineEvent.COMMIT_SUCCESS,
        PipelineState(
            phase="development_final_commit_review",
            loop_iterations={"development_analysis_iteration": 5},
        ),
        _default_pipeline_policy_with_loop_counter_max("development_analysis_iteration", 5),
    )

    assert "→ Development Analysis cap reached, skipping" in output


def test_emit_phase_transition_review_issues_found_set_for_review_phase() -> None:

    policy = PipelinePolicy(
        entry_phase="review",
        terminal_phase="done",
        phases={
            "review": PhaseDefinition(
                drain="review",
                role="review",
                clean_outcome="clean",
                transitions=PhaseTransition(on_success="done"),
            ),
            "done": PhaseDefinition(
                drain="done",
                role="terminal",
                terminal_outcome="success",
                transitions=PhaseTransition(on_success="done", on_loopback="done"),
            ),
            "failed_terminal": PhaseDefinition(
                drain="failed_terminal",
                role="terminal",
                terminal_outcome="failure",
                transitions=PhaseTransition(
                    on_success="failed_terminal", on_loopback="failed_terminal"
                ),
            ),
        },
        budget_counters={"iteration": BudgetCounterConfig(tracks_budget=True, default_max=4)},
        recovery=RecoveryPolicy(failed_route="failed_terminal"),
    )

    display = _StubDisplay()

    state = ReviewState(
        phase="done",
        previous_phase="review",
        review_outcome="issues",
    )

    runner_module.emit_phase_transition_if_changed(
        display,
        "review",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=policy,
    )

    exit_model = display._last_exit_model
    assert exit_model is not None
    assert exit_model.review_issues_found is True, (
        "review_issues_found must be True when transitioning from a review phase with issues"
    )


def test_emit_phase_transition_shows_skip_and_changes_for_capped_loopback() -> None:
    output = _real_display_output(
        PipelineState(phase="planning_analysis"),
        AnalysisDecisionEvent(phase="planning_analysis", decision="request_changes"),
        PipelineState(phase="planning", loop_iterations={"planning_analysis_iteration": 3}),
        _default_pipeline_policy_with_loop_counter_max("planning_analysis_iteration", 3),
    )

    assert "Planning Analysis → Planning  (→ request changes  final, skipping next)" in output, (
        output
    )


@pytest.mark.parametrize(
    ("before", "decision", "after", "line"),
    [
        (
            "development_analysis",
            "request_changes",
            "development",
            "Development Analysis → Development  (→ request changes)",
        ),
        (
            "planning_analysis",
            "completed",
            "development",
            "Planning Analysis → Development  (→ completed)",
        ),
        (
            "development_analysis",
            "completed",
            "development_final_commit_review",
            "Development Analysis → Development Final Commit Review  (→ completed)",
        ),
    ],
)
def test_the_transition_after_an_analysis_shows_its_verdict(
    before: str, decision: str, after: str, line: str
) -> None:
    output = _real_display_output(
        PipelineState(phase=before),
        AnalysisDecisionEvent(phase=before, decision=decision),
        PipelineState(phase=after),
        _DEFAULT_POLICY.pipeline,
    )

    assert line in output, output


def test_emit_phase_transition_review_issues_found_none_for_non_review_phase() -> None:
    display = _StubDisplay()
    state = PipelineState(
        phase="planning_analysis",
        previous_phase="planning",
        budget_caps={"iteration": 1},
        review_outcome="issues",
    )

    runner_module.emit_phase_transition_if_changed(
        display,
        "planning",
        state,
        verbosity=runner_module.Verbosity.VERBOSE,
        pipeline_policy=_DEFAULT_POLICY.pipeline,
    )

    exit_model = display._last_exit_model
    assert exit_model is not None
    assert exit_model.review_issues_found is None, (
        "review_issues_found must be None when transitioning from a non-review phase"
    )


def test_emit_phase_transition_shows_bypass_metadata_without_fake_decision() -> None:
    output = _real_display_output(
        PipelineState(phase="planning", loop_iterations={"planning_analysis_iteration": 3}),
        PipelineEvent.AGENT_SUCCESS,
        PipelineState(phase="development", loop_iterations={"planning_analysis_iteration": 3}),
        _default_pipeline_policy_with_loop_counter_max("planning_analysis_iteration", 3),
    )

    assert "→ Planning Analysis cap reached, skipping" in output
    assert "request changes" not in output
