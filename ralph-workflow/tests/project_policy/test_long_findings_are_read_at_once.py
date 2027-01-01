from __future__ import annotations

import pytest

from ralph.mcp.artifacts.markdown import parse_and_validate
from ralph.mcp.artifacts.markdown.registry import get_spec
from ralph.project_policy import analysis, open_points
from ralph.project_policy.analysis_decision import AnalysisDecision
from ralph.workspace.memory import MemoryWorkspace

_FALSE_ALARM = (
    "Kind: false_alarm. State: repaired. Now passes: a. Still fails: b. Evidence: both ran."
)
_VERDICT = (
    "Criterion: a rule. Expected observation: exit 1. Verdict: not met. Evidence: exit 0. "
    "Location: tools/a.py:1."
)
_LONG = (
    pytest.param("{label}" + " " * 20_000 + "x ", id="blanks"),
    pytest.param("{label} x " * 1_500, id="labels"),
)


def _rules(earlier: str, verdict: str) -> set[str]:
    _content, diagnostics = parse_and_validate(
        f"---\ntype: {analysis.ANALYSIS_ARTIFACT_TYPE}\nstatus: request_changes\n---\n\n"
        f"## Summary\n\n- [SUM-1] Reviewed.\n\n## Earlier Points\n\n- [OP-1] {earlier}\n\n"
        f"## What Came Up Short\n\n- [PR-001] {verdict}\n\n"
        f"## Criterion Verdicts\n\n- [PR-001] {verdict}\n",
        get_spec(analysis.ANALYSIS_ARTIFACT_TYPE),
    )
    return {diagnostic.rule_id for diagnostic in diagnostics}


@pytest.mark.parametrize("label", ["Kind:", "State:", "Now passes:", "Still fails:"])
@pytest.mark.parametrize("filler", _LONG)
def test_an_earlier_point_without_evidence_is_refused(label: str, filler: str) -> None:
    item = _FALSE_ALARM.replace(label, filler.format(label=label)).replace("Evidence:", "Proof")

    assert "ANALYSIS022" in _rules(item, _VERDICT)


@pytest.mark.parametrize("label", ["Criterion:", "Expected observation:", "Evidence:", "Location:"])
@pytest.mark.parametrize("filler", _LONG)
def test_a_verdict_is_validated(label: str, filler: str) -> None:
    verdict = _VERDICT.replace(label, filler.format(label=label))

    assert _rules("State: open. Evidence: as before.", verdict) == set()


@pytest.mark.parametrize("label", ["Criterion:", "Expected observation:", "Verdict:", "Evidence:"])
@pytest.mark.parametrize("filler", _LONG)
@pytest.mark.parametrize("last", ["Location:", "Place"])
def test_a_finding_is_told_to_the_next_round(label: str, filler: str, last: str) -> None:
    finding = _VERDICT.replace(label, filler.format(label=label)).replace("Location:", last)
    decision = AnalysisDecision(status="request_changes", what_came_up_short=[finding])

    (line,) = decision.feedback_lines()

    assert line.startswith("- ")


@pytest.mark.parametrize("label", ["Kind:", "Input:", "Criterion:"])
@pytest.mark.parametrize("filler", _LONG)
def test_a_finding_is_recorded_and_planned(label: str, filler: str) -> None:
    workspace = MemoryWorkspace()
    finding = f"Kind: false_alarm. Input: web/a.css. {_VERDICT}".replace(
        label, filler.format(label=label)
    )
    decision = AnalysisDecision(status="open_points", open_points=[finding])

    open_points.record_review(workspace, decision, tree="", decision_text="first")

    assert "- [OP-1]" in open_points.planning_notice(workspace)


@pytest.mark.parametrize(
    ("criterion", "refused"),
    [
        ("Is the fact right?", True),
        ("Does the guard rail check the fact?", False),
        ("A rule. Expected observation: a fact.", False),
        ("Does the command hold? Criterion: the fact.", True),
    ],
)
def test_only_an_unproven_fact_needs_no_verdict(criterion: str, refused: bool) -> None:
    verdict = _VERDICT.replace("a rule.", criterion, 1).replace("not met", "not evaluable")

    assert ("ANALYSIS020" in _rules("State: open. Evidence: x.", verdict)) is refused
