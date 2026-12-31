from __future__ import annotations

import pytest

from ralph.mcp.protocol.capability_mapping import SessionDrain
from ralph.prompts.template_context import TemplateContext
from ralph.prompts.template_engine import render_template
from ralph.prompts.types import SessionCapabilities, capability_template_variables


@pytest.mark.parametrize(
    ("name", "drain"),
    [
        ("planning", SessionDrain.PLANNING),
        ("planning_fallback", SessionDrain.PLANNING),
        ("planning_edit", SessionDrain.PLANNING),
        ("planning_edit_fallback", SessionDrain.PLANNING),
        ("planning_analysis", SessionDrain.ANALYSIS),
        ("developer_iteration", SessionDrain.DEVELOPMENT),
        ("developer_iteration_continuation", SessionDrain.DEVELOPMENT),
        ("developer_iteration_fallback", SessionDrain.DEVELOPMENT),
        ("development_analysis", SessionDrain.ANALYSIS),
    ],
)
def test_planner_developer_and_both_reviewers_read_the_same_rule_once(
    name: str, drain: SessionDrain
) -> None:
    context = TemplateContext.default()
    source = next(
        text for key, text in context.partials.items() if key.endswith("_measured_policy_facts")
    )
    rule = " ".join(source.split())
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

    assert " ".join(text.split()).count(rule) == 1
    assert "it puts every change to them back before the development commit" in rule
    assert "also the first number for a `RALPH-PENDING` entry" in rule
    assert "Do not plan, run or request a measurement to fill them in" in rule
    assert "not even as an optional step" in rule
    assert "stays pending blocks nothing and is no shortfall" in rule
