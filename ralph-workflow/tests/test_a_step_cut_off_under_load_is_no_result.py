from __future__ import annotations

import pytest

from ralph.mcp.protocol.capability_mapping import SessionDrain
from ralph.pipeline.gate_time_facts import CUT_OFF_STEP_RULE, TOO_SLOW_TASK, UNPROVEN_TASK
from ralph.project_policy import starters
from ralph.prompts.template_context import TemplateContext
from ralph.prompts.template_engine import render_template
from ralph.prompts.types import SessionCapabilities, capability_template_variables

RALPH_TEST_CHANGE_REASONS = {
    "test_a_step_cut_off_under_load_is_looked_into_and_never_counts_as_a_pass": (
        "An agent knew the old sentence and still ran the full gate 26 times on one tree because "
        "its plan asked for a green run. The rule is stricter now: it names the unchanged tree, "
        "scripts and the plan."
    ),
}
_READERS = pytest.mark.parametrize(
    ("name", "drain"),
    [
        ("developer_iteration", SessionDrain.DEVELOPMENT),
        ("developer_iteration_continuation", SessionDrain.DEVELOPMENT),
        ("developer_iteration_fallback", SessionDrain.DEVELOPMENT),
        ("development_analysis", SessionDrain.ANALYSIS),
    ],
)


def _rendered(name: str, drain: SessionDrain) -> str:
    context = TemplateContext.default()
    session = SessionCapabilities.defaults_for_drain(drain)
    text = render_template(
        context.registry.get_template(name),
        {
            **capability_template_variables(session.capabilities, session.policy_flags),
            "PRODUCT_CRITERIA": "Add the export.",
            "PRODUCT_CRITERIA_PATH": "fixtures/request.md",
            "PLAN": "",
            "PLAN_PATH": "fixtures/plan.md",
            "ANALYSIS_FEEDBACK": "",
            "ANALYSIS_FEEDBACK_PATH": "fixtures/feedback.md",
            "ARTIFACT_HISTORY_PATH": "",
            "HAS_DOCS_MCP": "",
            "IS_CONTINUATION": "",
            "LAST_RETRY_ERROR": "",
            "PRIOR_RESULT_MARKDOWN": "",
            "PRIOR_RESULT_STATUS": "",
            "SKILLS_INLINE_CONTENT": "",
        },
        context.partials,
    )
    return " ".join(text.split())


@_READERS
def test_a_step_cut_off_under_load_is_looked_into_and_never_counts_as_a_pass(
    name: str, drain: SessionDrain
) -> None:
    prompt = _rendered(name, drain)

    assert "Never repeat the full gate on an unchanged tree because steps were cut off" in prompt
    assert "neither by script nor because the plan asks for a green run" in prompt
    assert (
        "with its full time limit, run each step that was cut off once on its own. If it passes, say so"
        in prompt
    )
    assert "or this change could have made it slower, find out what takes the time" in prompt
    assert "Only if all you find is that the machine is busy, report the step" in prompt
    assert "with that evidence as one without a result, not as a pass" in prompt
    assert "does not keep the status from being `completed`" in prompt


@_READERS
def test_the_prompt_and_the_gate_notices_give_the_same_rule(name: str, drain: SessionDrain) -> None:
    for text in (_rendered(name, drain), TOO_SLOW_TASK, UNPROVEN_TASK):
        assert CUT_OFF_STEP_RULE in text
        assert "quieter machine" not in text


@_READERS
def test_a_step_that_hangs_is_repaired_whoever_caused_it(name: str, drain: SessionDrain) -> None:
    prompt = _rendered(name, drain)

    assert "A step that hangs, or that this change made slower, is a failure" in prompt
    assert "repair it, whoever caused the hang" in prompt


@_READERS
def test_a_named_failure_next_to_a_cut_off_step_stays_a_failure(
    name: str, drain: SessionDrain
) -> None:
    prompt = _rendered(name, drain)

    assert "A check or test that is named as failed is a real failure" in prompt
    assert "a red gate is yours to repair" in prompt


@_READERS
def test_the_result_names_every_run_and_every_failure(name: str, drain: SessionDrain) -> None:
    prompt = _rendered(name, drain)

    assert (
        "A check or test that is named as failed is a real failure, also next to a step that was "
        "cut off. Report how many full runs there were"
    ) in prompt
    assert (
        "every check or test that failed by name in any run, even if it passed alone later"
        in prompt
    )
    assert "If the project declares a full check, Ralph Workflow runs it itself" in prompt


def test_the_time_out_text_of_a_gate_script_allows_for_a_busy_machine() -> None:
    starter = " ".join(starters.read_starter("gate-script-policy.md").split())

    assert (
        "a slow gate is a DEFECT to be diagnosed, never a budget to be raised, while a run cut "
        "off on a busy machine has no result and is not repeated to wait for a quiet one; the "
        "step that was cut off is run once on its own"
    ) in starter
