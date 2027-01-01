from __future__ import annotations

from pathlib import Path

import pytest

from ralph.project_policy import (
    agents_md,
    analysis,
    cli_integration,
    markers,
    remediation,
    status_bar,
)
from ralph.project_policy._readiness_assessment import ReadinessAssessment
from ralph.project_policy.status_bar import readiness_footer_label
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_readiness_footer_label_renders_three_states": "the footer says in plain words what the letters S, I and O stood for, and shows nothing when nothing was assessed",
    "test_readiness_assessment_dimensions_are_all_default_false": "what no review has judged is not assessed (None) instead of false, which read like a failure",
    "test_cli_ready_emit_threads_three_dimensions": "the report says in words what the last policy review found instead of printing true and false",
    "test_cli_integration_module_imports_readiness_emission": "the wording moved to ReadinessAssessment.describe, whose output the emission test checks for every state",
    "test_emit_readiness_assessment_derives_truthful_notes": "one line in words replaces the three values and their note, and not assessed is a state of its own",
    "test_agents_md_condense_reports_dimension_values": "the tracked block names the three dimensions without their values, which differ between the worktrees of one project",
    "test_agents_md_condense_refreshes_dimensions_after_first_call": "the tracked block holds no values any more, so a second call has nothing to refresh",
    "test_remediation_and_analysis_prompts_render_dimension_values": "the prompts answer yes, no or not assessed",
}


def test_readiness_assessment_dimensions_are_all_default_false() -> None:
    a = ReadinessAssessment()
    assert a.structure_complete is False
    assert a.implementation_verified is None
    assert a.outcome_evidence_reviewed is None


def test_readiness_footer_label_renders_three_states() -> None:
    def label(*, implementation: bool | None, outcomes: bool | None) -> str | None:
        return readiness_footer_label(
            ReadinessAssessment(
                structure_complete=True,
                implementation_verified=implementation,
                outcome_evidence_reviewed=outcomes,
            )
        )

    assert label(implementation=True, outcomes=True) == "Policy ready, declared checks confirmed"
    assert (
        label(implementation=True, outcomes=False)
        == "Policy ready, declared checks partly confirmed"
    )
    assert (
        label(implementation=False, outcomes=False) == "Policy ready, declared checks not confirmed"
    )
    assert label(implementation=None, outcomes=None) is None
    assert readiness_footer_label(ReadinessAssessment()) == "Policy files incomplete"


def test_nothing_is_shown_in_the_footer_when_nothing_was_assessed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shown: list[str] = []
    monkeypatch.setattr(
        status_bar, "show_phase_status", lambda _display, model: shown.append(model.phase_label)
    )

    for verified in (None, True):
        status_bar.push_readiness_assessment_status_bar(
            object(),
            WorkspaceScope(Path()),
            ReadinessAssessment(
                structure_complete=True,
                implementation_verified=verified,
                outcome_evidence_reviewed=verified,
            ),
        )

    assert shown == ["Policy ready, declared checks confirmed"]


def test_agents_md_ready_template_names_three_dimensions() -> None:
    template = agents_md._AGENTS_READY_TEMPLATE.format(
        begin=markers.AGENTS_BLOCK_BEGIN,
        end=markers.AGENTS_BLOCK_END,
        canonical_dir=markers.CANONICAL_DIR,
    )
    assert "structure complete" in template
    assert "implementation verified" in template
    assert "outcome evidence reviewed" in template
    assert "structural READY is NOT semantic correctness" in template
    assert "load only its effective bounded policy portfolio" in template


def test_remediation_prompt_names_three_dimensions() -> None:
    from ralph.prompts.template_engine import render_template
    from ralph.prompts.template_registry import (
        _packaged_template_cache,
        load_partial_templates,
        packaged_template_root,
    )

    template = _packaged_template_cache.get(
        "policy_remediation.jinja", root=packaged_template_root()
    )
    partials = load_partial_templates((packaged_template_root(),))
    rendered = render_template(
        template,
        {
            "findings_block": "",
            "analysis_feedback_block": "",
            "analysis_feedback_summary": "",
            "analysis_feedback_status": "",
            "canonical_dir": markers.CANONICAL_DIR,
            "gate_script_policy_path": "docs/ralph-workflow-policy/gate-script-policy.md",
            "approved_tools": "make pytest mypy ruff",
            "agents_block_begin": markers.AGENTS_BLOCK_BEGIN,
            "agents_block_end": markers.AGENTS_BLOCK_END,
            "verify_tool_names": "tool",
            "submit_tool_names": "tool",
            "declare_complete_tool_names": "tool",
            "artifact_type": "policy_remediation",
            "migrated_marker": markers.MIGRATED_MARKER_TEMPLATE.format(target="x"),
            "LAST_RETRY_ERROR": "",
        },
        partials,
    )
    assert "structure complete" in rendered
    assert "implementation verified" in rendered
    assert "outcome evidence reviewed" in rendered
    assert "structural READY is NOT semantic correctness" in rendered


def test_cli_ready_emit_threads_three_dimensions() -> None:
    from ralph.project_policy.models import ReadinessResult, ReadinessStatus

    assessment = ReadinessAssessment(
        structure_complete=True,
        implementation_verified=False,
        outcome_evidence_reviewed=False,
    )
    result = ReadinessResult(
        status=ReadinessStatus.READY,
        assessment=assessment,
        findings=[],
    )
    report = result.to_report()
    assert any("Policy files: complete." in line for line in report)
    assert any("Declared checks: not confirmed" in line for line in report)


def test_cli_integration_module_imports_readiness_emission() -> None:
    import inspect

    src = inspect.getsource(cli_integration)
    assert "readiness-assessment:" in src
    assert "push_readiness_assessment_status_bar" in src


@pytest.mark.parametrize(
    ("sc", "iv", "oer", "files", "checks"),
    [
        (True, True, True, "complete", "Declared checks: confirmed in the last policy review."),
        (
            True,
            True,
            False,
            "complete",
            "Declared checks: the last policy review confirmed some, but did not try all.",
        ),
        (
            True,
            False,
            False,
            "complete",
            "Declared checks: not confirmed in the last policy review.",
        ),
        (True, None, None, "complete", "has not been assessed yet"),
        (False, None, None, "incomplete", "has not been assessed yet"),
    ],
)
def test_emit_readiness_assessment_derives_truthful_notes(
    *, sc: bool, iv: bool | None, oer: bool | None, files: str, checks: str
) -> None:
    emitted: list[str] = []
    cli_integration._emit_and_push_readiness_assessment(
        emitted.append,
        display=None,
        workspace_scope=WorkspaceScope(Path()),
        assessment=ReadinessAssessment(
            structure_complete=sc,
            implementation_verified=iv,
            outcome_evidence_reviewed=oer,
        ),
        push_status=False,
    )

    (line,) = emitted
    assert f"Policy files: {files}." in line
    assert checks in line


def test_agents_md_condense_reports_dimension_values() -> None:
    ws = MemoryWorkspace()
    ws.write(markers.AGENTS_MD, "# User intro\n")
    agents_md.bootstrap(ws)

    agents_md.condense_placeholder_block(ws)

    content = ws.read(markers.AGENTS_MD)
    assert "structure complete, implementation verified, and outcome evidence reviewed" in content
    assert "structure complete=" not in content


def test_agents_md_condense_refreshes_dimensions_after_first_call() -> None:
    ws = MemoryWorkspace()
    ws.write(markers.AGENTS_MD, "# User intro\n")
    agents_md.bootstrap(ws)

    first = agents_md.condense_placeholder_block(ws, drop_values=True)
    assert first == [markers.AGENTS_MD]
    content = ws.read(markers.AGENTS_MD)

    second = agents_md.condense_placeholder_block(ws, drop_values=True)
    assert second == []
    assert ws.read(markers.AGENTS_MD) == content

    ws_user = MemoryWorkspace()
    custom = (
        f"{markers.AGENTS_BLOCK_BEGIN}\n"
        f"Read the policies under {markers.CANONICAL_DIR} first.\n"
        f"{markers.AGENTS_BLOCK_END}\n"
    )
    ws_user.write(markers.AGENTS_MD, custom)
    assert (
        agents_md.condense_placeholder_block(
            ws_user,
            drop_values=True,
        )
        == []
    )
    assert ws_user.read(markers.AGENTS_MD) == custom


def test_remediation_and_analysis_prompts_render_dimension_values() -> None:
    ws = MemoryWorkspace()
    assessment = ReadinessAssessment(
        structure_complete=True,
        implementation_verified=True,
        outcome_evidence_reviewed=False,
    )
    rem_prompt = remediation._render_prompt([], workspace=ws, assessment=assessment)
    assert "structure_complete=yes" in rem_prompt
    assert "implementation_verified=yes" in rem_prompt
    assert "outcome_evidence_reviewed=no" in rem_prompt

    rem_prompt_none = remediation._render_prompt([], workspace=ws, assessment=None)
    assert "structure_complete=not assessed" in rem_prompt_none
    assert "implementation_verified=not assessed" in rem_prompt_none
    assert "outcome_evidence_reviewed=not assessed" in rem_prompt_none

    analysis_prompt = analysis._render_prompt(ws, assessment=assessment)
    assert "structure_complete=yes" in analysis_prompt
    assert "implementation_verified=yes" in analysis_prompt
    assert "outcome_evidence_reviewed=no" in analysis_prompt

    analysis_prompt_none = analysis._render_prompt(ws, assessment=None)
    assert "structure_complete=not assessed" in analysis_prompt_none
    assert "implementation_verified=not assessed" in analysis_prompt_none
    assert "outcome_evidence_reviewed=not assessed" in analysis_prompt_none
