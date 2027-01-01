from __future__ import annotations

import pytest

from ralph.project_policy import analysis, open_points
from ralph.project_policy.analysis_decision import AnalysisDecision
from ralph.workspace.memory import MemoryWorkspace

_ESCAPE = "Kind: escape. "
_CONSTRUCTED = "Kind: false_alarm. "
_REAL = "Kind: false_alarm. Input: web/app.css. "
_STATEMENT = "Kind: wrong_statement. "
_REPEATED = "Kind: repeated_check. "
_CAUGHT = "State: caught. Evidence: the seed exits 1, without it 0."
_OPEN = "State: open. Evidence: as before."
_PASSES_NOW = (
    "Kind: false_alarm. State: repaired. Now passes: a.css, exit 0. Still fails: b.css, exit 1. "
    "Evidence: both ran."
)
_NEW = (
    "- [PR-001] Criterion: another rule. Expected observation: exit 1. Verdict: not met. "
    "Evidence: exit 0. Location: tools/a.py:1."
)


def _same_as(number: int) -> str:
    return f"Kind: duplicate. State: repaired. Same as: [OP-{number}]. Evidence: the same."


def _follow_up(
    recorded: tuple[tuple[str, bool], ...], *reviews: tuple[str, ...]
) -> tuple[open_points.OpenPoints, str, bool]:
    workspace = MemoryWorkspace()
    open_points.record_review(
        workspace,
        AnalysisDecision(
            status="request_changes",
            open_points=[f"{kind}Criterion: a rule." for kind, back in recorded if not back],
            what_came_up_short=[f"{kind}Criterion: a rule." for kind, back in recorded if back],
        ),
        tree="",
        decision_text="first",
        begun=open_points.OpenPoints(follow_up=True),
        is_tracked=lambda _path: True,
    )
    status, refused = "", False
    for number, items in enumerate(reviews):
        asked = open_points.begin_review(workspace, follow_up=True, may_send_back=True)
        listed = "\n".join(f"- [OP-{at}] {item}" for at, item in enumerate(items, start=1))
        workspace.write(
            analysis.ANALYSIS_ARTIFACT_REL_PATH,
            f"---\ntype: {analysis.ANALYSIS_ARTIFACT_TYPE}\nstatus: open_points\n---\n\n"
            f"## Summary\n\n- [SUM-1] Reviewed.\n\n## Earlier Points\n\n{listed}\n\n"
            f"## Open Points\n\n{_NEW}\n\n## Criterion Verdicts\n\n{_NEW}\n",
        )
        submitted = analysis.read_analysis_decision(workspace)
        refused = bool(
            open_points.scope_refusals(workspace, "request_changes", submitted.earlier_points)
        )
        decision = open_points.within_scope(submitted, asked)
        status = decision.status
        kept = open_points.record_review(
            workspace, decision, tree="", decision_text=str(number), begun=asked
        )
    return kept, status, refused


def _numbers(record: open_points.OpenPoints, among: int) -> list[int]:
    return [point.number for point in record.points if point.number <= among]


@pytest.mark.parametrize("recorded", [_ESCAPE, "", "Kind: something_else. ", "Kind: duplicate. "])
@pytest.mark.parametrize(
    "item",
    [
        "Kind: wrong_statement. State: repaired. Evidence: the text says so.",
        "Kind: repeated_check. State: repaired. Evidence: one is gone.",
        "Kind: false_alarm. State: caught. Now passes: a. Still fails: b. Evidence: both ran.",
        _PASSES_NOW,
        "Kind: duplicate. State: repaired. Same as: [OP-2]. Evidence: the same.",
    ],
)
def test_an_escape_under_another_kind_stays_open_and_goes_back(recorded: str, item: str) -> None:
    left, status, refused = _follow_up(((recorded, True),), (item,))

    assert _numbers(left, 1) == [1]
    assert status == "request_changes"
    assert refused


def test_a_kind_given_later_changes_nothing() -> None:
    renamed = "Kind: false_alarm. State: open. Evidence: I think it is one."

    left, status, _refused = _follow_up(((_ESCAPE, True),), (renamed,), (_PASSES_NOW,))

    assert _numbers(left, 1) == [1]
    assert left.points[0].kind == "escape"
    assert status == "request_changes"


@pytest.mark.parametrize("item", [_CAUGHT, f"Kind: escape. {_CAUGHT}"])
@pytest.mark.parametrize("recorded", [_ESCAPE, ""])
def test_a_caught_seed_closes_an_escape(recorded: str, item: str) -> None:
    left, status, refused = _follow_up(((recorded, True),), (item,))

    assert _numbers(left, 1) == []
    assert status == "open_points"
    assert not refused


@pytest.mark.parametrize("recorded", [_CONSTRUCTED, _STATEMENT, _REPEATED])
def test_a_later_review_without_the_kind_closes_no_other_point(recorded: str) -> None:
    left, _status, refused = _follow_up(((recorded, True),), (_CAUGHT,))

    assert _numbers(left, 1) == [1]
    assert refused


@pytest.mark.parametrize(
    ("kinds", "items", "expected"),
    [
        ((_ESCAPE, _CONSTRUCTED), (_same_as(2), _PASSES_NOW), [1]),
        ((_ESCAPE, _ESCAPE), (_same_as(2), _same_as(1)), [1, 2]),
        ((_ESCAPE, _ESCAPE), (_same_as(2), _OPEN), [1, 2]),
        ((_STATEMENT, _STATEMENT), (_same_as(2), _same_as(1)), [1, 2]),
        ((_STATEMENT, _CONSTRUCTED), (_same_as(2), _PASSES_NOW), [1]),
        ((_STATEMENT, _CONSTRUCTED), (_same_as(2), _OPEN), [1, 2]),
        ((_REAL, _ESCAPE), (_same_as(2), _OPEN), [1, 2]),
        ((_STATEMENT, _ESCAPE), (_same_as(1), _OPEN), [1, 2]),
        ((_STATEMENT, _ESCAPE), (_same_as(1), _CAUGHT), [1]),
        ((_STATEMENT, _ESCAPE), (_same_as(9), _OPEN), [1, 2]),
    ],
)
def test_a_duplicate_that_nothing_stands_in_for_stays_open(
    kinds: tuple[str, str], items: tuple[str, str], expected: list[int]
) -> None:
    left, status, refused = _follow_up(tuple((kind, True) for kind in kinds), items)

    assert _numbers(left, 2) == expected
    assert status == "request_changes"
    assert refused


def test_the_other_point_goes_back_in_place_of_its_duplicate() -> None:
    recorded = ((_ESCAPE, False), (_STATEMENT, True))

    left, status, refused = _follow_up(recorded, (_OPEN, _same_as(1)))

    assert [(point.number, point.sent_back) for point in left.points][:1] == [(1, True)]
    assert _numbers(left, 2) == [1]
    assert status == "request_changes"
    assert not refused


def test_a_duplicate_closes_with_the_caught_point_it_names() -> None:
    left, status, refused = _follow_up(((_ESCAPE, True), (_REPEATED, True)), (_CAUGHT, _same_as(1)))

    assert _numbers(left, 2) == []
    assert status == "open_points"
    assert not refused
