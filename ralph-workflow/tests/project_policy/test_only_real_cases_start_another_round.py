from __future__ import annotations

import json

import pytest

from ralph.project_policy import analysis, open_points
from ralph.project_policy.analysis_decision import AnalysisDecision
from ralph.workspace.memory import MemoryWorkspace

_TRACKED = frozenset({"python/pyproject.toml", "web/app.css"})
_REST = "Expected observation: exit 0. Verdict: not met. Evidence: exit 1. Location: tools/a.py:1."


def _item(fields: str, name: str) -> str:
    return f"{fields}Criterion: {name}. {_REST}"


_CONSTRUCTED = "Kind: false_alarm. "
_REAL = "Kind: false_alarm. Input: `python/pyproject.toml`. "
_ESCAPE = "Kind: escape. "
_STATEMENT = "Kind: wrong_statement. "
_REPEATED = "Kind: repeated_check. "

_SECOND_REVIEW = (
    _item(_CONSTRUCTED, "a quoted import inside a string is rejected"),
    _item(_CONSTRUCTED, "an inline script is taken for a path"),
    _item(_CONSTRUCTED, "a class inside a function hides an import"),
    _item(_CONSTRUCTED, "a crash of the spare backend ends the capture"),
    _item(_CONSTRUCTED, "a very long temporary path breaks the socket"),
    _item(_REPEATED, "the hosted time limit is checked twice"),
    _item(_STATEMENT, "the text says 24 s and the code 12 s"),
    _item(_STATEMENT, "the last-run fact cites a stub"),
)
_THIRD_REVIEW = (
    _item(_ESCAPE, "a url that ends like a comment hides the next import"),
    _item(_CONSTRUCTED, "a path of 28 wide characters is rejected"),
    _item(_REAL, "a project manifest is read as the policy portfolio"),
    _item(_CONSTRUCTED, "an inline expression is taken for a path"),
    _item(_CONSTRUCTED, "a nested class hides an import"),
    _item(_CONSTRUCTED, "an empty document fails the capture"),
    _item(_CONSTRUCTED, "a wrapped hosted installer is rejected"),
    _item(_STATEMENT, "the baseline says 20 and the count is 19"),
    _item(_REPEATED, "the first suite start is checked twice"),
)
_BOTH_FIELDS = "Now passes: the same input, exit 0. Still fails: a real violation, exit 1. "


def _document(short: tuple[str, ...], earlier: tuple[str, ...]) -> str:
    items = "\n".join(f"- [PR-{n:03d}] {text}" for n, text in enumerate(short, start=1))
    found = f"## What Came Up Short\n\n{items}\n\n## Criterion Verdicts\n\n{items}\n"
    judged = "## Earlier Points\n\n" + "\n".join(earlier) + "\n\n" if earlier else ""
    return (
        f"---\ntype: {analysis.ANALYSIS_ARTIFACT_TYPE}\nstatus: request_changes\n---\n\n"
        f"## Summary\n\n- [SUM-1] Reviewed.\n\n{judged}{found if short else ''}"
    )


def _review(
    workspace: MemoryWorkspace, short: tuple[str, ...], earlier: tuple[str, ...] = ()
) -> AnalysisDecision:
    asked = open_points.begin_review(workspace, follow_up=True, may_send_back=True)
    text = _document(short, earlier)
    workspace.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, text)
    submitted = analysis.read_analysis_decision(workspace)
    decision = open_points.within_scope(submitted, asked, _TRACKED.__contains__)
    open_points.record_review(
        workspace,
        decision,
        tree="",
        decision_text=text,
        begun=asked,
        is_tracked=_TRACKED.__contains__,
    )
    return decision


def _closed(number: int, kind: str, fields: str = "") -> str:
    return f"- [OP-{number}] {kind}State: repaired. {fields}Evidence: run again."


def _open(number: int) -> str:
    return f"- [OP-{number}] State: open. Evidence: as before."


def _numbers(workspace: MemoryWorkspace, *, sent_back: bool) -> list[int]:
    points = open_points.load(workspace).points
    return [point.number for point in points if point.sent_back is sent_back]


def test_the_replayed_reviews_send_back_only_what_the_project_shows() -> None:
    workspace = MemoryWorkspace()
    old = _item("", "the old statement names a tool nobody uses")
    workspace.write(
        ".agent/policy_open_points.json",
        json.dumps(
            {
                "points": [{"number": 1, "text": old, "sent_back": True, "reports": []}],
                "last_number": 1,
                "reviews": 1,
                "follow_up": False,
                "commits": [],
                "reviewed_tree": "",
                "decision_digest": "",
            }
        ),
    )

    second = _review(workspace, _SECOND_REVIEW, (_open(1),))

    assert second.status == "request_changes"
    assert second.what_came_up_short == list(_SECOND_REVIEW[5:])
    assert _numbers(workspace, sent_back=False) == [2, 3, 4, 5, 6]
    assert _numbers(workspace, sent_back=True) == [1, 7, 8, 9]

    repaired = (
        _closed(1, _STATEMENT),
        *(_closed(number, _CONSTRUCTED, _BOTH_FIELDS) for number in range(2, 7)),
        _open(7),
        _closed(8, _STATEMENT),
        _open(9),
    )
    third = _review(workspace, _THIRD_REVIEW, repaired)

    assert third.status == "request_changes"
    assert third.what_came_up_short == [_THIRD_REVIEW[n] for n in (0, 2, 7, 8)]
    assert len(third.open_points) == 5
    left = [point.number for point in open_points.load(workspace).points]
    assert left == [1, 7, 9, *range(10, 19)]
    assert _numbers(workspace, sent_back=True) == [1, 7, 9, 15, 16, 17, 18]

    repaired = (
        "- [OP-1] State: caught. Evidence: the seed exits 1, without it 0.",
        _closed(7, _REPEATED),
        _closed(9, _STATEMENT),
        *(_open(number) for number in range(10, 15)),
        _closed(15, _STATEMENT),
        *(_open(number) for number in range(16, 19)),
    )
    _review(workspace, (), repaired)
    assert _numbers(workspace, sent_back=True) == [15, 16, 17, 18]


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        (_CONSTRUCTED, "open_points"),
        ("Kind: false_alarm. Input: . ", "open_points"),
        ("Kind: false_alarm. Input: web/unknown.css. ", "open_points"),
        ("Kind: false_alarm. Input: a string as in web/app.css. ", "open_points"),
        ("Kind: `false_alarm`. Input: web/app.css. ", "request_changes"),
        (_REAL, "request_changes"),
        (_ESCAPE, "request_changes"),
        (_STATEMENT, "request_changes"),
        (_REPEATED, "request_changes"),
        ("", "request_changes"),
        ("Kind: something_else. ", "request_changes"),
        ("The note said Kind: false_alarm. ", "request_changes"),
    ],
)
def test_the_declared_fields_decide_what_starts_a_round(fields: str, status: str) -> None:
    workspace = MemoryWorkspace()
    text = _item(fields, "a rule")

    decision = _review(workspace, (text,))

    assert decision.status == status
    assert [point.text for point in open_points.load(workspace).points] == [text]


def test_the_first_review_sends_back_every_finding() -> None:
    first = AnalysisDecision(status="request_changes", what_came_up_short=list(_SECOND_REVIEW))

    assert open_points.within_scope(first, open_points.OpenPoints()) == first


def test_a_constructed_case_of_the_first_review_starts_no_second_repair() -> None:
    workspace = MemoryWorkspace()
    text = _document(_SECOND_REVIEW[:1], ())
    workspace.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, text)
    analysis.keep_unrecorded_points(workspace)
    asked = open_points.begin_review(workspace, follow_up=True, may_send_back=True)

    assert "(sent back)" not in open_points.review_lines(asked)[0]
    assert (
        open_points.scope_refusals(workspace, "open_points", _judging(_open(1)).earlier_points)
        == ()
    )
    still_open = AnalysisDecision(
        status="request_changes", earlier_points=_judging(_open(1)).earlier_points
    )
    decision = open_points.within_scope(still_open, asked)
    assert decision.status == "open_points"
    assert open_points.with_points_sent_back(decision, asked).what_came_up_short == []


def _judging(item: str) -> AnalysisDecision:
    workspace = MemoryWorkspace()
    workspace.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, _document((_item("", "x"),), (item,)))
    return analysis.read_analysis_decision(workspace)


@pytest.mark.parametrize(
    ("recorded", "item", "closes"),
    [
        (_CONSTRUCTED, "- [OP-1] State: caught. Evidence: exit 1.", False),
        (_CONSTRUCTED, _closed(1, _STATEMENT), False),
        (_CONSTRUCTED, _closed(1, _CONSTRUCTED, _BOTH_FIELDS), True),
        (_ESCAPE, _closed(1, _REPEATED), False),
        (_STATEMENT, _closed(1, _STATEMENT), True),
        (_REPEATED, _closed(1, _REPEATED), True),
        (_REPEATED, _closed(1, _STATEMENT), False),
        (_ESCAPE, "- [OP-1] State: caught. Evidence: exit 1, without it 0.", True),
        ("", _closed(1, _REPEATED), False),
        ("", _closed(1, _CONSTRUCTED, _BOTH_FIELDS), False),
        ("", "- [OP-1] State: caught. Evidence: exit 1, without it 0.", True),
    ],
)
def test_a_point_closes_only_as_the_kind_it_was_recorded_with(
    recorded: str, item: str, closes: bool
) -> None:
    workspace = MemoryWorkspace()
    _review(workspace, (_item(recorded, "a rule"),))

    refused = open_points.scope_refusals(
        workspace, "request_changes", _judging(item).earlier_points
    )
    _review(workspace, (_item(_ESCAPE, "another rule"),), (item,))

    assert (1 not in [point.number for point in open_points.load(workspace).points]) is closes
    assert bool(refused) is not closes


def test_planning_reads_the_kinds_with_constructed_cases_last() -> None:
    workspace = MemoryWorkspace()
    _review(workspace, (_item(_CONSTRUCTED, "rare"), _item(_REAL, "real"), _item("", "old")))

    notice = open_points.planning_notice(workspace)
    document = workspace.read(open_points.POINTS_DOCUMENT_REL_PATH)

    listed = [line for line in notice.splitlines() if line.startswith("- [OP-")]
    assert listed == [
        "- [OP-2] (false alarm, project file) real",
        "- [OP-3] old",
        "- [OP-1] (false alarm, constructed input) rare",
    ]
    assert document.index("Criterion: old") < document.index("Criterion: rare")
