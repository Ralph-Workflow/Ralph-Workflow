from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.checked_accessors import as_object_dict, loads_json
from ralph.project_policy import analysis, cache, open_points, pipeline_driver, preflight
from ralph.project_policy.models import ReadinessStatus
from ralph.project_policy.pipeline_graph import PHASE_REMEDIATION
from ralph.workspace.memory import MemoryWorkspace
from tests.project_policy.policy_corpus import seed_complete_corpus, stack

if TYPE_CHECKING:
    from collections.abc import Callable

_RECORD = ".agent/policy_open_points.json"
_COPY = f"{_RECORD}.copy"
_AFRESH = "Judge every guard rail afresh"
_CAUGHT = (
    "## Earlier Points\n\n- [OP-1] State: caught. Evidence: the seed exits 1, without it 0\n\n"
)


def _decision(status: str, *, earlier: str = "") -> str:
    verdict = "met" if status == "completed" else "not met"
    item = (
        "- [PR-001] Criterion: `make bypass` rejects a noqa. Expected observation: exit 1. "
        f"Verdict: {verdict}. Evidence: the seed. Location: tools/audit.py:1.\n"
    )
    short = "" if status == "completed" else f"## What Came Up Short\n\n{item}\n"
    return (
        f"---\ntype: {analysis.ANALYSIS_ARTIFACT_TYPE}\nstatus: {status}\n---\n\n"
        f"## Summary\n\n- [SUM-1] Reviewed.\n\n{earlier}{short}## Criterion Verdicts\n\n{item}"
    )


def _with_an_open_point(ws: MemoryWorkspace | None = None) -> MemoryWorkspace:
    ws = ws or MemoryWorkspace()
    seed_complete_corpus(ws)
    ws.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, _decision("request_changes"))
    analysis.keep_unrecorded_points(ws)
    ws.remove(analysis.ANALYSIS_ARTIFACT_REL_PATH)
    return ws


class _DiskFullWorkspace(MemoryWorkspace):
    full = False
    full_from = ""

    def write(self, path: str, content: str) -> None:
        full = self.full or path == self.full_from
        super().write(path, content[: len(content) // 2] if full else content)
        if full:
            raise OSError("no space left on device")


class _UnreadableWorkspace(MemoryWorkspace):
    refused: tuple[str, ...] = ()

    def read(self, path: str) -> str:
        if path in self.refused:
            raise OSError("too many open files")
        return super().read(path)


def _damage(ws: MemoryWorkspace, *paths: str) -> None:
    for path in paths:
        ws.write(path, "{broken")


def _start(
    ws: MemoryWorkspace,
    review: str,
    prompts: list[str],
    during_review: Callable[[], None] = lambda: None,
    said: list[str] | None = None,
) -> ReadinessStatus:
    before = preflight.run_policy_readiness_preflight(ws, stack())
    if not before.has_open_points():
        return before.status

    def _agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del progress_check
        assert phase != PHASE_REMEDIATION
        prompts.append(ws.read(prompt_path))
        during_review()
        if review:
            ws.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, review)
        return True

    result = pipeline_driver.run_policy_pipeline(
        ws,
        stack(),
        [],
        invoke_agent=_agent,
        emit=(said if said is not None else []).append,
        only_points=True,
        reviewable_tree=lambda: "tree",
    )
    if said is not None:
        said.extend(result.report_lines)
    return result.status


def _identifiers(ws: MemoryWorkspace) -> list[str]:
    return [point.identifier for point in open_points.load(ws).points]


def test_a_damaged_record_is_restored_from_its_copy() -> None:
    ws = _with_an_open_point()
    _damage(ws, _RECORD)

    assert _identifiers(ws) == ["OP-1"]
    assert ws.read(f"{_RECORD}.unreadable") == "{broken"
    _damage(ws, _COPY)
    assert _identifiers(ws) == ["OP-1"]


def test_a_write_that_breaks_off_leaves_the_record_as_it_was() -> None:
    ws = _DiskFullWorkspace()
    open_points.record_round_commit(ws, "a" * 40)
    before = ws.read(_RECORD)
    ws.full = True

    open_points.record_round_commit(ws, "b" * 40)

    assert ws.read(_RECORD) == before
    assert ws.read(_COPY) == before


def test_a_loss_that_cannot_be_written_down_is_still_known_at_the_next_start() -> None:
    ws = _DiskFullWorkspace()
    seed_complete_corpus(ws)
    cache.write_cache(ws, stack(), ReadinessStatus.READY)
    _damage(ws, _RECORD)
    ws.full = True

    for _ in range(2):
        found = preflight.run_policy_readiness_preflight(ws, stack())
        assert found.status is ReadinessStatus.OPEN_POINTS
    assert ws.read(_RECORD) == "{broken"


def test_a_damaged_record_that_never_had_a_copy_is_set_aside_and_the_loss_recorded() -> None:
    ws = MemoryWorkspace()
    _damage(ws, _RECORD)

    assert open_points.load(ws).record_lost
    assert ws.read(f"{_RECORD}.unreadable") == "{broken"
    assert ws.read(_RECORD) == ws.read(_COPY) != "{broken"


@pytest.mark.parametrize("path", [_RECORD, _COPY])
def test_both_files_change_or_none_does(path: str) -> None:
    ws = _DiskFullWorkspace()
    open_points.record_round_commit(ws, "a" * 40)
    before = ws.read(_COPY)
    ws.full_from = f"{path}.tmp"

    open_points.record_round_commit(ws, "b" * 40)

    assert ws.read(_RECORD) == ws.read(_COPY) == before


@pytest.mark.parametrize(
    ("refused", "known"), [((_RECORD,), ["OP-1"]), ((_COPY,), ["OP-1"]), ((_RECORD, _COPY), [])]
)
def test_a_read_error_that_passes_destroys_no_valid_record(
    refused: tuple[str, ...], known: list[str]
) -> None:
    ws = _UnreadableWorkspace()
    _with_an_open_point(ws)
    before = ws.read(_RECORD)
    ws.refused = refused

    during = open_points.load(ws)
    if not known:
        open_points.begin_rounds(ws)
        open_points.record_round_commit(ws, "a" * 40)
        open_points.begin_review(ws, follow_up=True, may_send_back=True)
        ws.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, _decision("request_changes"))
        analysis.keep_unrecorded_points(ws)
    ws.refused = ()

    assert [point.identifier for point in during.points] == known
    assert during.record_lost is (known == [])
    assert ws.read(_RECORD) == ws.read(_COPY) == before
    assert not ws.exists(f"{_RECORD}.unreadable")


def test_a_damaged_record_waits_for_a_copy_that_cannot_be_read_now() -> None:
    ws = _UnreadableWorkspace()
    open_points.record_round_commit(ws, "a" * 40)
    _damage(ws, _RECORD)
    ws.refused = (_COPY,)

    assert open_points.load(ws).record_lost
    ws.refused = ()
    assert open_points.load(ws).commits == ("a" * 40,)


def test_a_deleted_record_is_restored_from_its_copy() -> None:
    ws = _with_an_open_point()
    ws.remove(_RECORD)

    assert _identifiers(ws) == ["OP-1"]


def test_a_record_written_before_the_copy_existed_is_not_damaged() -> None:
    ws = _with_an_open_point()
    fields = as_object_dict(loads_json(ws.read(_RECORD)))
    del fields["record_lost"]
    ws.write(_RECORD, json.dumps(fields))
    ws.remove(_COPY)

    record = open_points.load(ws)

    assert [point.identifier for point in record.points] == ["OP-1"]
    assert not record.record_lost


def test_without_a_valid_copy_only_a_complete_review_approves() -> None:
    ws = _with_an_open_point()
    cache.write_cache(ws, stack(), ReadinessStatus.READY)
    _damage(ws, _RECORD, _COPY)
    prompts: list[str] = []

    waiting = preflight.run_policy_readiness_preflight(ws, stack())

    assert waiting.status is ReadinessStatus.OPEN_POINTS
    assert "earlier points unknown because their record was damaged" in waiting.report_lines[0]
    assert _start(ws, _decision("completed"), prompts) is ReadinessStatus.READY
    assert _AFRESH in prompts[0]
    assert "This is a follow-up review" not in prompts[0]
    assert _start(ws, "", prompts) is ReadinessStatus.READY
    assert len(prompts) == 1


def test_what_the_complete_review_finds_is_kept_and_the_record_is_known_again() -> None:
    ws = _with_an_open_point()
    _damage(ws, _RECORD, _COPY)
    prompts: list[str] = []

    assert _start(ws, _decision("request_changes"), prompts) is ReadinessStatus.OPEN_POINTS
    assert _start(ws, "", prompts) is ReadinessStatus.OPEN_POINTS

    assert len(prompts) == 1
    assert _identifiers(ws) == ["OP-1"]
    assert "unknown" not in open_points.load(ws).summary


def test_a_review_without_a_result_leaves_the_loss_in_place_for_the_next_start() -> None:
    ws = _with_an_open_point()
    _damage(ws, _RECORD, _COPY)
    prompts: list[str] = []
    said: list[str] = []

    assert _start(ws, "", prompts, said=said) is ReadinessStatus.OPEN_POINTS
    assert "the review gave no result; still earlier points unknown" in said[-1]
    assert _start(ws, _decision("completed"), prompts) is ReadinessStatus.READY
    assert all(_AFRESH in prompt for prompt in prompts)


def test_a_review_that_failed_does_not_end_the_loss() -> None:
    ws = _with_an_open_point()
    _damage(ws, _RECORD, _COPY)
    prompts: list[str] = []

    assert _start(ws, _decision("failed"), prompts) is ReadinessStatus.OPEN_POINTS
    assert open_points.load(ws).record_lost
    _start(ws, "", prompts)
    assert _AFRESH in prompts[1]
    assert "This is a follow-up review" not in prompts[1]


def test_a_decision_left_by_a_stopped_run_does_not_end_the_loss() -> None:
    ws = _with_an_open_point()
    _damage(ws, _RECORD, _COPY)
    ws.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, _decision("completed"))

    result = preflight.run_policy_readiness_preflight(ws, stack())

    assert result.status is ReadinessStatus.OPEN_POINTS
    assert open_points.load(ws).record_lost


@pytest.mark.parametrize(
    ("earlier", "status", "left"),
    [("", ReadinessStatus.OPEN_POINTS, ["OP-1"]), (_CAUGHT, ReadinessStatus.READY, [])],
)
def test_damage_during_a_review_loses_no_point(
    earlier: str, status: ReadinessStatus, left: list[str]
) -> None:
    ws = _with_an_open_point()
    review = _decision("completed", earlier=earlier)
    submitted = MemoryWorkspace()
    submitted.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, review)
    judged = analysis.read_analysis_decision(submitted).earlier_points

    def _damage_and_submit() -> None:
        _damage(ws, _RECORD, _COPY)
        assert open_points.scope_refusals(ws, "completed", judged) == ()

    assert _start(ws, review, [], during_review=_damage_and_submit) is status
    assert _identifiers(ws) == left
