from __future__ import annotations

import pytest

from ralph.mcp.artifacts.markdown import parse_and_validate
from ralph.mcp.artifacts.markdown.registry import get_spec
from ralph.mcp.artifacts.typed_artifacts import normalize_analysis_decision_content
from ralph.project_policy import analysis, open_points
from ralph.project_policy.analysis_decision import AnalysisDecision
from ralph.workspace.memory import MemoryWorkspace

_PASSES = "Now passes: `python/pyproject.toml`, exit 0."
_FAILS = "Still fails: a list without a closing bracket, exit 1."
_FALSE_ALARM = f"Kind: false_alarm. State: repaired. {_PASSES} {_FAILS} Evidence: both ran."
_STATEMENT = "Kind: wrong_statement. State: repaired. Evidence: the text says 12 s, as make.mk:7."
_REPEATED = "Kind: repeated_check. State: repaired. Evidence: only `make lint` runs it now."


def _document(status: str, item: str) -> str:
    verdict = (
        "- [PR-001] Criterion: `make x`. Expected observation: the seed fails. Verdict: met. "
        "Evidence: exit 1. Location: tools/audit.py:1."
    )
    return (
        f"---\ntype: {analysis.ANALYSIS_ARTIFACT_TYPE}\nstatus: {status}\n---\n\n"
        f"## Summary\n\n- [SUM-1] Reviewed.\n\n## Earlier Points\n\n- [OP-1] {item}\n\n"
        f"## Criterion Verdicts\n\n{verdict}\n"
    )


def _reviewed(status: str, item: str, recorded: str = "") -> open_points.OpenPoints:
    workspace = MemoryWorkspace()
    open_points.record_review(
        workspace,
        AnalysisDecision(
            status="request_changes", what_came_up_short=[f"{recorded}Criterion: a rule."]
        ),
        tree="",
        decision_text="first",
    )
    workspace.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, _document(status, item))
    decision = analysis.read_analysis_decision(workspace)
    return open_points.record_review(workspace, decision, tree="", decision_text="second")


@pytest.mark.parametrize(
    ("recorded", "item"),
    [
        ("Kind: false_alarm. ", _FALSE_ALARM),
        ("Kind: false_alarm. ", _FALSE_ALARM.replace("repaired", "caught")),
        ("Kind: false_alarm. ", _FALSE_ALARM.replace(" ", " " * 300)),
        ("Kind: wrong_statement. ", _STATEMENT),
        ("Kind: repeated_check. ", _REPEATED),
        ("Kind: escape. ", "Kind: escape. State: caught. Evidence: the seed exits 1."),
        ("", "State: caught. Evidence: the seed exits 1, without it 0."),
    ],
)
def test_a_proven_repair_closes_its_point(recorded: str, item: str) -> None:
    content, diagnostics = parse_and_validate(
        _document("completed", item), get_spec(analysis.ANALYSIS_ARTIFACT_TYPE)
    )

    assert diagnostics == []
    assert normalize_analysis_decision_content(content)["status"] == "completed"
    assert _reviewed("completed", item, recorded).points == ()


@pytest.mark.parametrize(
    "item",
    [
        f"Kind: false_alarm. State: repaired. {_PASSES} Evidence: it ran.",
        f"Kind: false_alarm. State: repaired. {_FAILS} Evidence: it ran.",
        f"Kind: false_alarm. State: repaired. Now passes: . {_FAILS} Evidence: it ran.",
        f"Kind: false_alarm. State: repaired. {_PASSES} Still fails: . Evidence: it ran.",
        "Kind: false_alarm. State: repaired. Evidence: Now passes: a. Still fails: b.",
        "Kind: false_alarm. State: caught. Evidence: the seed exits 1, without it 0.",
        "Kind: escape. State: repaired. Evidence: the rule was rewritten.",
        "Kind: something_else. State: repaired. Evidence: it is fine now.",
        "Kind: something_else. State: caught. Evidence: the seed exits 1, without it 0.",
        "Kind: false alarm. State: caught. Evidence: the seed exits 1, without it 0.",
        "Kind: **false_alarm**. State: caught. Evidence: the seed exits 1, without it 0.",
        "Kind: . State: caught. Evidence: the seed exits 1, without it 0.",
        "Kind: repeated_check. Kind: false_alarm. State: repaired. Evidence: one is gone.",
        "State: repaired. Kind: repeated_check. Evidence: one is gone.",
        "Kind: duplicate. State: repaired. Evidence: the same as OP-2.",
        "Kind: duplicate. State: repaired. Same as: the other one. Evidence: the same.",
        f"Kind: false_alarm. State: repaired. {_FAILS} {_PASSES} Evidence: swapped.",
        "Kind: false_alarm. State: repaired. Now passes: <input, exit code>. Still fails: "
        "<violation of the same rule, exit code>. Evidence: both ran.",
        "State: repaired. Evidence: it is fine now.",
    ],
)
def test_a_repair_that_is_not_proven_leaves_the_point_open(item: str) -> None:
    recorded = item.partition("State:")[0]
    _content, diagnostics = parse_and_validate(
        _document("completed", item), get_spec(analysis.ANALYSIS_ARTIFACT_TYPE)
    )

    assert any("needs every earlier point to be closed" in found.message for found in diagnostics)
    assert [point.number for point in _reviewed("open_points", item, recorded).points] == [1]


@pytest.mark.parametrize("kind", ["", "Kind: false_alarm. ", "Kind: something_else. "])
def test_an_open_point_stays_whatever_its_kind(kind: str) -> None:
    item = f"{kind}State: open. Evidence: same input, exit 1."
    _content, diagnostics = parse_and_validate(
        _document("open_points", item), get_spec(analysis.ANALYSIS_ARTIFACT_TYPE)
    )

    assert diagnostics == []
    assert [point.number for point in _reviewed("open_points", item).points] == [1]


def test_the_planner_is_told_what_closes_a_point() -> None:
    workspace = MemoryWorkspace()
    open_points.record_review(
        workspace,
        AnalysisDecision(status="open_points", open_points=["Criterion: a rule."]),
        tree="",
        decision_text="first",
    )

    assert "closes a point when its repair is proven" in open_points.planning_notice(workspace)
