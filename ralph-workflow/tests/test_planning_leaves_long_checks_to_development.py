from __future__ import annotations

import pytest

from ralph.mcp.protocol.capability_mapping import SessionDrain
from ralph.prompts.template_context import TemplateContext
from ralph.prompts.template_engine import render_template
from ralph.prompts.types import SessionCapabilities, capability_template_variables

_PLANNERS = ("planning", "planning_fallback", "planning_edit", "planning_edit_fallback")
_DEVELOPERS = (
    "developer_iteration",
    "developer_iteration_continuation",
    "developer_iteration_fallback",
)
_SKILL_STATES = pytest.mark.parametrize("skill_installed", ("true", ""))
_CHECKS_FOR_DEVELOPMENT = (
    "Run focused checks during work and the full gate before completion",
    "keep diagnosing or repairing it",
)
_PROOF_BEFORE_A_CLAIM = (
    "Use verification-before-completion before claiming work is complete",
    "Run fresh verification commands before claiming work is complete",
)
_LONG_RUNS = "the full gate, a long test run, a build, a render, or a game or browser run"
_BANS = (
    "Never weaken a gate.",
    "Never add a lint or type-check suppression (`# noqa`, `# type: ignore`): review rejects it.",
    "Never cite volatile evidence (`tmp/`, `.agent/`, logs, `*.ndjson` ledgers) by line, "
    "count, or excerpt in a committed file.",
    "Never re-point a drifted citation or re-record one run's timing in a budget fact; "
    "replace the check's oracle instead.",
)


def _rendered(name: str, drain: SessionDrain, skill_installed: str = "true") -> str:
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
            "SKILL_INSTALLED_VERIFICATION_BEFORE_COMPLETION": skill_installed,
        },
        context.partials,
    )
    return " ".join(text.split())


@_SKILL_STATES
@pytest.mark.parametrize("name", _PLANNERS)
def test_every_planner_reads_and_leaves_long_checks_to_the_plan(
    name: str, skill_installed: str
) -> None:
    prompt = _rendered(name, SessionDrain.PLANNING, skill_installed)

    for sentence in (*_CHECKS_FOR_DEVELOPMENT, *_PROOF_BEFORE_A_CLAIM):
        assert sentence not in prompt
    assert "run only short checks that decide what to plan" in prompt
    assert f"Do not start {_LONG_RUNS}" in prompt
    assert "make that run the first step of the work unit that depends on it" in prompt
    assert "say what to do for each outcome" in prompt
    assert "If several units depend on it, give it a unit of its own before them" in prompt


@pytest.mark.parametrize("name", _PLANNERS)
def test_a_plan_asks_for_the_full_gate_but_not_for_a_green_one_at_any_price(name: str) -> None:
    prompt = _rendered(name, SessionDrain.PLANNING)

    assert "Plan one run of the full gate and the repair of every failure it names" in prompt
    assert (
        "Do not make a green run the condition for finishing if steps were only cut off at a time "
        "limit" in prompt
    )
    assert "development reports those as having no result, never as a pass" in prompt


@pytest.mark.parametrize("name", _PLANNERS)
def test_the_limit_comes_before_the_delegation_guidance_and_covers_subagents(name: str) -> None:
    prompt = _rendered(name, SessionDrain.PLANNING)

    limit = prompt.index("Subagents have the same limits")
    assert limit < prompt.index("## DELEGATION GUIDANCE")


@pytest.mark.parametrize("name", _DEVELOPERS)
def test_the_developer_still_runs_focused_checks_and_the_full_gate(name: str) -> None:
    prompt = _rendered(name, SessionDrain.DEVELOPMENT)

    for sentence in _CHECKS_FOR_DEVELOPMENT:
        assert sentence in prompt
    assert "run only short checks that decide what to plan" not in prompt
    assert 'only cut off, follow "No exemption for surfaced failures"' in prompt


@pytest.mark.parametrize(
    ("name", "drain"),
    [
        *((name, SessionDrain.PLANNING) for name in _PLANNERS),
        *((name, SessionDrain.DEVELOPMENT) for name in _DEVELOPERS),
    ],
)
def test_planner_and_developer_get_the_same_bans(name: str, drain: SessionDrain) -> None:
    prompt = _rendered(name, drain)

    for ban in _BANS:
        assert ban in prompt


def test_the_plan_reviewer_does_not_fault_a_check_that_was_left_to_development() -> None:
    prompt = _rendered("planning_analysis", SessionDrain.ANALYSIS)

    assert f"neither the planner nor you may start {_LONG_RUNS}" in prompt
    assert "do not fault it for the missing result" in prompt
    assert "do not call the criterion `not evaluable` because of it" in prompt
    assert "says what to do for each outcome" in prompt
    assert "a unit of its own before the several units" in prompt
    assert "Fault a plan that states an unchecked point as fact" in prompt


def test_the_plan_reviewer_is_not_told_to_run_the_gate_or_to_fail_for_lack_of_it() -> None:
    prompt = _rendered("planning_analysis", SessionDrain.ANALYSIS)

    assert "the full gate before completion" not in prompt
    assert "If proof cannot complete, use `failed`" not in prompt
    assert "a long run that the plan leaves to development as described above" in prompt
