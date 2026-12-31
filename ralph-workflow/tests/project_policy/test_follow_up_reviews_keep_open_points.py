from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.artifacts.markdown import parse_and_validate
from ralph.mcp.artifacts.markdown.registry import get_spec
from ralph.project_policy import (
    analysis,
    cache,
    open_points,
    pipeline_driver,
    preflight,
    remediation,
)
from ralph.project_policy.analysis_decision import AnalysisDecision
from ralph.project_policy.models import PolicyFinding, ReadinessStatus
from ralph.project_policy.pipeline_graph import PHASE_REMEDIATION
from ralph.project_policy.reset import reset_policy_state
from ralph.workspace.memory import MemoryWorkspace
from tests.project_policy.policy_corpus import seed_complete_corpus, stack

if TYPE_CHECKING:
    from collections.abc import Callable

_NOQA = "a file-wide noqa escaped `make bypass`"
_MATCH = "ten match branches escaped `make size`"
_HASH = "a double hash passed `make comments`, which caught it before"


def _item(number: int, criterion: str, verdict: str, evidence: str = "exit 0") -> str:
    return (
        f"- [PR-{number:03d}] Criterion: {criterion}. Expected observation: the seed fails. "
        f"Verdict: {verdict}. Evidence: {evidence}. Location: tools/audit.py:{number}."
    )


def _decision(
    status: str,
    *,
    met: tuple[str, ...] = (),
    short: tuple[str, ...] = (),
    left: tuple[str, ...] = (),
    earlier: tuple[str, ...] = (),
) -> str:
    rows = [*((text, "met") for text in met), *((text, "not met") for text in (*short, *left))]
    items = [_item(n, text, verdict) for n, (text, verdict) in enumerate(rows, start=1)]
    first = len(met)
    sections = [
        ("Summary", ["- [SUM-1] Reviewed."]),
        ("Earlier Points", list(earlier)),
        ("What Came Up Short", items[first : first + len(short)]),
        ("Open Points", items[first + len(short) :]),
        ("Criterion Verdicts", items),
    ]
    head = f"---\ntype: {analysis.ANALYSIS_ARTIFACT_TYPE}\nstatus: {status}\n---\n"
    return head + "".join(
        f"\n## {name}\n\n" + "\n".join(lines) + "\n" for name, lines in sections if lines
    )


def _caught(number: int, evidence: str = "the seed exits 1, without it 0") -> str:
    return f"- [OP-{number}] State: caught. Evidence: {evidence}"


def _open(number: int, evidence: str = "same seed, exit 0") -> str:
    return f"- [OP-{number}] State: open. Evidence: {evidence}"


def _judging(*items: str) -> AnalysisDecision:
    ws = MemoryWorkspace()
    document = _decision("request_changes", short=("`make x`",), earlier=items)
    ws.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, document)
    return analysis.read_analysis_decision(ws)


@dataclass
class _Agents:
    workspace: MemoryWorkspace
    reviews: list[str]
    during_round: Callable[[int], None] = lambda _round: None
    trace: str = ""
    prompts: list[str] = field(default_factory=list)

    def __call__(self, *, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del progress_check
        if phase == PHASE_REMEDIATION:
            self.trace += "R"
            seed_complete_corpus(self.workspace)
            self.during_round(self.trace.count("R"))
            return True
        self.trace += "A"
        self.prompts.append(self.workspace.read(prompt_path))
        self.workspace.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, self.reviews.pop(0))
        return True


def _finding() -> PolicyFinding:
    return PolicyFinding("RWP-CORE:x", "docs/x.md", "missing", "create it")


def _titles(workspace: MemoryWorkspace) -> list[str]:
    return [point.title for point in open_points.load(workspace).points]


def _run(
    agents: _Agents, said: list[str] | None = None, *, next_start: bool = False
) -> ReadinessStatus:
    findings = [] if next_start else [_finding()]
    result = pipeline_driver.run_policy_pipeline(
        agents.workspace,
        stack(),
        findings,
        invoke_agent=agents,
        emit=(said if said is not None else []).append,
        only_points=next_start,
        reviewable_tree=lambda: "tree",
    )
    return result.status


def test_a_new_gap_found_later_is_kept_and_sends_nothing_back() -> None:
    ws = MemoryWorkspace()
    agents = _Agents(
        ws,
        [
            _decision("request_changes", short=(_NOQA,)),
            _decision("open_points", earlier=(_caught(1),), left=(_MATCH,)),
        ],
    )
    said: list[str] = []

    assert _run(agents, said) is ReadinessStatus.OPEN_POINTS
    assert agents.trace == "RARA"
    assert _titles(ws) == [_MATCH]
    assert any("1 open point" in line for line in said)
    assert not any("ready (validator clean, analysis approved)" in line for line in said)


def test_the_first_review_cannot_leave_points_open() -> None:
    ws = MemoryWorkspace()
    agents = _Agents(
        ws,
        [
            _decision("open_points", left=(_NOQA,)),
            _decision("completed", met=("`make x`",), earlier=(_caught(1),)),
        ],
    )

    assert _run(agents) is ReadinessStatus.READY
    assert agents.trace == "RARA"
    assert "follow-up review" not in agents.prompts[0]
    assert _titles(ws) == []


def test_an_old_seed_that_still_escapes_goes_back_whatever_the_status_says() -> None:
    ws = MemoryWorkspace()
    agents = _Agents(
        ws,
        [
            _decision("request_changes", short=(_NOQA,)),
            _decision("open_points", earlier=(_open(1),)),
            _decision("open_points", earlier=(_caught(1),), left=(_MATCH,)),
        ],
    )

    assert _run(agents) is ReadinessStatus.OPEN_POINTS
    assert agents.trace == "RARARA"


def test_a_guard_rail_the_round_made_worse_goes_back() -> None:
    ws = MemoryWorkspace()
    agents = _Agents(
        ws,
        [
            _decision("request_changes", short=(_NOQA,)),
            _decision("request_changes", earlier=(_caught(1),), short=(_HASH,), left=(_MATCH,)),
            _decision("open_points", earlier=(_caught(3), _open(2))),
        ],
    )

    assert _run(agents) is ReadinessStatus.OPEN_POINTS
    assert agents.trace == "RARARA"
    assert f"[OP-3] (sent back) Criterion: {_HASH}" in agents.prompts[2]
    assert f"[OP-2] Criterion: {_MATCH}" in agents.prompts[2]
    assert _titles(ws) == [_MATCH]


def test_what_the_last_review_sent_back_stays_open_after_the_last_round() -> None:
    ws = MemoryWorkspace()
    again = _decision("request_changes", earlier=(_open(1),))
    agents = _Agents(ws, [_decision("request_changes", short=(_NOQA,)), again, again])
    said: list[str] = []

    assert _run(agents, said) is ReadinessStatus.BLOCKED
    assert agents.trace == "RARARAR"
    assert _titles(ws) == [_NOQA]
    assert any("planning gets 1 open point from the review" in line for line in said)


def test_a_point_nobody_judged_stays() -> None:
    ws = MemoryWorkspace()
    agents = _Agents(
        ws,
        [
            _decision("request_changes", short=(_NOQA, _MATCH)),
            _decision("request_changes", earlier=(_caught(1),), short=(_HASH,)),
            _decision("completed", met=("`make x`",), earlier=(_caught(2), _caught(3))),
        ],
    )

    assert _run(agents) is ReadinessStatus.READY
    assert f"[OP-2] (sent back) Criterion: {_MATCH}" in agents.prompts[2]
    assert _titles(ws) == []


def test_the_follow_up_review_gets_ralphs_own_record_of_the_rounds() -> None:
    ws = MemoryWorkspace()

    def commit(number: int) -> None:
        open_points.record_round_commit(ws, f"{number}" * 40)

    agents = _Agents(
        ws,
        [
            _decision("request_changes", short=(_NOQA,)),
            _decision("completed", met=("`make x`",), earlier=(_caught(1),)),
        ],
        during_round=commit,
    )
    open_points.record_round_commit(ws, "f" * 40)

    assert _run(agents) is ReadinessStatus.READY
    prompt = agents.prompts[1]
    assert f"started at commit `{'1' * 40}^`" in prompt
    assert f"- `{'1' * 40}`\n- `{'2' * 40}`" in prompt
    assert "f" * 40 not in prompt
    assert "commits by others may lie between them and are not its work" in prompt
    assert "never on the full gate or a suite" in prompt
    assert "a clean case taken from the real project was removed or replaced" in prompt
    assert "a seed that failed before now passes" in prompt
    assert "a sample of the new ones is mostly false alarms" in prompt


def _left_open(ws: MemoryWorkspace) -> None:
    seed_complete_corpus(ws)
    ws.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, _decision("request_changes", short=(_NOQA,)))


def test_the_remediation_repairs_the_rule_and_not_the_example() -> None:
    decision = AnalysisDecision(status="request_changes", what_came_up_short=[_item(1, _NOQA, "")])

    prompt = remediation.render_remediation_prompt([], decision)

    assert "Repair the rule, not the example" in prompt
    assert "one usual variant that you choose yourself" in prompt
    assert "Keep a clean case from the project's real files" in prompt
    assert "does not finish within its own time limit proves nothing" in prompt
    assert "Repair the rule" not in remediation.render_remediation_prompt([_finding()])


def test_the_first_review_names_the_rule_and_accepts_no_unfinished_guard_rail() -> None:
    agents = _Agents(MemoryWorkspace(), [_decision("completed", met=("`make x`",))])
    assert _run(agents) is ReadinessStatus.READY
    prompt = agents.prompts[0]

    assert "the broken rule and its expected result" in prompt
    assert "that does not finish within its own time limit" in prompt


def test_a_run_stopped_before_ralph_read_the_review_loses_no_point() -> None:
    ws = MemoryWorkspace()
    _left_open(ws)
    cache.write_cache(ws, stack(), ReadinessStatus.READY)

    first = preflight.run_policy_readiness_preflight(ws, stack())
    second = preflight.run_policy_readiness_preflight(ws, stack())

    assert first.status is second.status is ReadinessStatus.OPEN_POINTS
    assert not first.is_ready()
    assert _titles(ws) == [_NOQA]


def test_an_unreadable_record_is_kept_and_not_overwritten() -> None:
    ws = MemoryWorkspace()
    ws.write(".agent/policy_open_points.json", "{broken")

    open_points.record_round_commit(ws, "1" * 40)

    assert ws.read(".agent/policy_open_points.json.unreadable") == "{broken"


def test_a_reset_keeps_the_points() -> None:
    ws = MemoryWorkspace()
    _left_open(ws)
    preflight.run_policy_readiness_preflight(ws, stack())

    reset_policy_state(ws)

    assert _titles(ws) == [_NOQA]


@pytest.mark.parametrize(
    ("review", "status", "left"),
    [
        (
            _decision("completed", met=("`make x`",), earlier=(_caught(1),)),
            ReadinessStatus.READY,
            [],
        ),
        (
            _decision("open_points", earlier=(_open(1),)),
            ReadinessStatus.OPEN_POINTS,
            [_NOQA],
        ),
        (
            _decision("request_changes", earlier=(_caught(1),), short=(_HASH,)),
            ReadinessStatus.OPEN_POINTS,
            [_HASH],
        ),
    ],
)
def test_the_next_start_reviews_once_and_starts_no_round(
    review: str, status: ReadinessStatus, left: list[str]
) -> None:
    ws = MemoryWorkspace()
    _left_open(ws)
    preflight.run_policy_readiness_preflight(ws, stack())
    agents = _Agents(ws, [review])

    assert _run(agents, next_start=True) is status
    assert agents.trace == "A"
    assert "No remediation round follows this review" in agents.prompts[0]
    assert _titles(ws) == left

    if left:
        assert _run(agents, next_start=True) is ReadinessStatus.OPEN_POINTS
        assert agents.trace == "A"


def test_planning_and_its_review_read_the_same_points() -> None:
    ws = MemoryWorkspace()
    assert open_points.planning_notice(ws) == open_points.plan_review_notice(ws) == ""
    _left_open(ws)
    preflight.run_policy_readiness_preflight(ws, stack())

    planner = open_points.planning_notice(ws)

    assert "left 1 open point; the policy is not approved" in planner
    assert f"- [OP-1] {_NOQA}" in planner
    document = ws.read(open_points.POINTS_DOCUMENT_REL_PATH)
    for kept in (_NOQA, "Expected observation: the seed fails", "tools/audit.py:1"):
        assert kept in document
    assert open_points.plan_review_notice(ws).startswith(planner)


@pytest.mark.parametrize(
    ("status", "items", "refusal"),
    [
        ("completed", [], "missing: OP-1"),
        ("open_points", [_open(1)], "still open: OP-1"),
        ("open_points", [_caught(1), _caught(4)], "no earlier point: OP-4"),
        ("open_points", [_caught(1)], ""),
        ("request_changes", [_open(1)], ""),
    ],
)
def test_a_submission_must_judge_every_earlier_point(
    status: str, items: list[str], refusal: str
) -> None:
    ws = MemoryWorkspace()
    _left_open(ws)
    preflight.run_policy_readiness_preflight(ws, stack())
    open_points.begin_review(ws, follow_up=True, may_send_back=True)

    refused = "\n".join(open_points.scope_refusals(ws, status, _judging(*items).earlier_points))

    assert refusal in refused
    assert bool(refused) is bool(refusal)


def test_the_first_review_is_refused_open_points_at_submission() -> None:
    refused = open_points.scope_refusals(MemoryWorkspace(), "open_points", [])

    assert "first, complete review" in refused[0]


@pytest.mark.parametrize(
    ("document", "rule"),
    [
        (_decision("open_points", left=(_MATCH,)), ""),
        (_decision("request_changes", short=(_HASH,), left=(_MATCH,)), ""),
        (_decision("open_points", met=(_MATCH,)), "ANALYSIS022"),
        (_decision("open_points", short=(_HASH,), left=(_MATCH,)), "ANALYSIS002"),
        (_decision("completed", left=(_MATCH,)), "ANALYSIS002"),
        (_decision("completed", met=(_MATCH,), earlier=(_open(1),)), "ANALYSIS022"),
        (_decision("open_points", left=(_MATCH,), earlier=(_open(1), _caught(1))), "REF002"),
        (_decision("open_points", left=(_MATCH,), earlier=("- [OP-1] Gone.",)), "ANALYSIS022"),
        (
            _decision(
                "open_points",
                left=(_MATCH,),
                earlier=("- [OP-1] The old note says State: caught. Evidence: exit 0",),
            ),
            "ANALYSIS022",
        ),
        (_decision("open_points", left=(_MATCH,), earlier=(_open(1, ""),)), "SPEC006"),
        (
            _decision(
                "open_points", left=(_MATCH,), earlier=("- [PR-1] State: open. Evidence: x",)
            ),
            "ANALYSIS022",
        ),
    ],
)
def test_the_artifact_keeps_open_points_apart(document: str, rule: str) -> None:
    content, diagnostics = parse_and_validate(document, get_spec(analysis.ANALYSIS_ARTIFACT_TYPE))

    assert (rule in {diagnostic.rule_id for diagnostic in diagnostics}) is bool(rule)
    if not rule:
        assert diagnostics == []
        assert _MATCH in str(content["open_points"])


def test_no_other_review_can_leave_open_points() -> None:
    document = _decision("open_points", left=(_MATCH,)).replace(
        analysis.ANALYSIS_ARTIFACT_TYPE, "planning_analysis_decision"
    )

    _content, diagnostics = parse_and_validate(document, get_spec("planning_analysis_decision"))

    assert diagnostics != []


@pytest.mark.parametrize("status", ["request_changes", "open_points"])
def test_an_open_earlier_point_is_enough_for_a_decision(status: str) -> None:
    _content, diagnostics = parse_and_validate(
        _decision(status, earlier=(_open(1),)), get_spec(analysis.ANALYSIS_ARTIFACT_TYPE)
    )

    assert diagnostics == []


def _reviewed_again(ws: MemoryWorkspace, review: str) -> open_points.OpenPoints:
    _left_open(ws)
    preflight.run_policy_readiness_preflight(ws, stack())
    agents = _Agents(ws, [review])
    _run(agents, next_start=True)
    return open_points.load(ws)


def test_two_reports_that_quote_the_same_point_are_both_kept() -> None:
    ws = MemoryWorkspace()
    left = (f"[OP-1] {_MATCH}", f"[OP-1] {_HASH}")

    _reviewed_again(ws, _decision("open_points", left=left, earlier=(_open(1),)))

    assert _titles(ws) == [_NOQA, *left]
    assert [point.number for point in open_points.load(ws).points] == [1, 2, 3]


@pytest.mark.parametrize(
    "review",
    [
        _decision(
            "open_points",
            left=(_MATCH,),
            earlier=(_open(1, "the old report said State: caught. Verdict: met but exit 0"),),
        ),
        _decision("open_points", met=(f"the guard of [OP-1] {_NOQA}",), left=(_MATCH,)),
        _decision("completed", met=(f"[OP-1] {_NOQA}",)),
    ],
)
def test_no_sentence_closes_a_point(review: str) -> None:
    ws = MemoryWorkspace()

    record = _reviewed_again(ws, review)

    assert record.points[0].number == 1
    assert _titles(ws)[0] == _NOQA


def test_a_new_report_never_replaces_the_seed() -> None:
    ws = MemoryWorkspace()
    review = _decision("open_points", earlier=(_open(1, "same seed, exit 0"),))

    record = _reviewed_again(ws, review)

    line = open_points.review_lines(record)[0]
    assert f"Criterion: {_NOQA}" in line
    assert "Evidence: exit 0. Location: tools/audit.py:1." in line
    assert "Still open in review 2: same seed, exit 0" in line


def test_a_review_of_only_the_points_covers_the_rounds_commits() -> None:
    ws = MemoryWorkspace()
    open_points.record_round_commit(ws, "1" * 40)

    assert _reviewed_again(ws, _decision("open_points", earlier=(_open(1),))).commits == ()


def test_a_bare_completed_closes_nothing_and_ends_after_the_usual_rounds() -> None:
    ws = MemoryWorkspace()
    bare = _decision("completed", met=("`make x`",))
    agents = _Agents(ws, [_decision("request_changes", short=(_NOQA,)), bare, bare])
    said: list[str] = []

    assert _run(agents, said) is ReadinessStatus.BLOCKED
    assert agents.trace == "RARARAR"
    assert _titles(ws) == [_NOQA]
    assert sum("'completed' is no approval" in line for line in said) == 2


def test_a_bare_completed_at_the_next_start_costs_one_review() -> None:
    ws = MemoryWorkspace()
    _left_open(ws)
    preflight.run_policy_readiness_preflight(ws, stack())
    agents = _Agents(ws, [_decision("completed", met=("`make x`",))])
    said: list[str] = []

    assert _run(agents, said, next_start=True) is ReadinessStatus.OPEN_POINTS
    assert _run(agents, said, next_start=True) is ReadinessStatus.OPEN_POINTS
    assert agents.trace == "A"
    assert _titles(ws) == [_NOQA]
    assert any("treated as 'open_points'" in line for line in said)
