from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.mcp.tools.md_artifact import handle_verify_md_artifact
from ralph.pipeline.state import PipelineState
from ralph.project_policy import analysis, cli_integration, open_points
from ralph.project_policy.models import PolicyFinding, ReadinessResult, ReadinessStatus
from ralph.project_policy.pipeline_graph import PHASE_ANALYSIS, PHASE_REMEDIATION
from ralph.project_policy.policy_mode import PolicyMode
from ralph.project_policy.verify_command import (
    UNRUNNABLE_VERIFY_COMMAND_ID,
    defer_verify_command_repair,
)
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._support.typed_accessors import must_dict_list, must_mapping
from tests._tool_artifact_2_helper_mocksession import MockSession
from tests._tool_artifact_2_helper_mockworkspace import MockWorkspace
from tests.project_policy.policy_corpus import seed_complete_corpus

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.project_policy.analysis import InvokePolicyAgent
    from ralph.workspace.protocol import Workspace

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_deferred_project_check_does_not_approve_open_points": (
        "a review is now also due without a counted point when the record of the points was lost, so "
        "the result carries that instead of a number; both assertions are unchanged"
    ),
}

_ITEM = (
    "- [PR-001] Criterion: {criterion}. Expected observation: the seed fails. "
    "Verdict: not met. Evidence: exit 0. Location: tools/audit.py:1."
)


def _decision(status: str, heading: str, criterion: str) -> str:
    item = _ITEM.format(criterion=criterion)
    return (
        f"---\ntype: {analysis.ANALYSIS_ARTIFACT_TYPE}\nstatus: {status}\n---\n\n"
        f"## Summary\n\n- [SUM-1] Reviewed.\n\n## {heading}\n\n{item}\n\n"
        f"## Criterion Verdicts\n\n{item}\n"
    )


_SENT_BACK = _decision("request_changes", "What Came Up Short", "a noqa escaped `make bypass`")
_EARLIER = "## Earlier Points\n\n- [OP-1] State: open. Evidence: same seed, exit 0.\n\n"
_STILL_OPEN = (
    f"---\ntype: {analysis.ANALYSIS_ARTIFACT_TYPE}\nstatus: open_points\n---\n\n"
    f"## Summary\n\n- [SUM-1] Reviewed.\n\n{_EARLIER}"
)


def _with_an_open_point(workspace: Workspace) -> None:
    workspace.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, _SENT_BACK)
    analysis.keep_unrecorded_points(workspace)
    assert len(open_points.load(workspace).points) == 1


def _reviewer(phases: list[str]) -> Callable[[Workspace], InvokePolicyAgent]:
    def _factory(workspace: Workspace) -> InvokePolicyAgent:
        def _agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
            del prompt_path, progress_check
            phases.append(phase)
            workspace.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, _STILL_OPEN)
            return True

        return _agent

    return _factory


def _start(
    workspace: MemoryWorkspace,
    mode: PolicyMode = PolicyMode.NORMAL,
    *,
    phase: str = "planning",
    said: list[str] | None = None,
) -> list[str]:
    root = "/test/open-points"
    phases: list[str] = []
    cli_integration.run_project_policy_readiness(
        load_result=cli_integration.LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=root, allowed_roots=[root]),
            initial_state=PipelineState(phase=phase, policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="test-open-points",
        ),
        display_context=make_display_context(),
        workspace_factory=lambda: workspace,
        emit_factory=(said if said is not None else []).append,
        invoke_remediation_agent_factory=_reviewer(phases),
        is_tty=lambda: False,
        working_tree_snapshot=lambda _scope: frozenset(),
        commit_policy_updates=lambda _scope, _dirty: (),
        land_policy_round=lambda _scope, _config, _dirty: (),
        mode=mode,
    )
    return phases


def test_a_start_reviews_open_points_once_for_each_committed_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trees = {"now": "tree-1"}
    monkeypatch.setattr(cli_integration, "committed_tree", lambda _root: trees["now"])
    workspace = MemoryWorkspace()
    seed_complete_corpus(workspace)
    _with_an_open_point(workspace)

    assert _start(workspace) == [PHASE_ANALYSIS]
    assert _start(workspace) == []
    trees["now"] = "tree-2"
    assert _start(workspace) == [PHASE_ANALYSIS]
    assert len(open_points.load(workspace).points) == 1


@pytest.mark.parametrize(("mode", "allowed"), [(PolicyMode.NORMAL, 1), (PolicyMode.RUN_AGENTS, 3)])
def test_the_status_bar_counts_only_the_reviews_that_can_run(
    monkeypatch: pytest.MonkeyPatch, mode: PolicyMode, allowed: int
) -> None:
    shown: list[tuple[int, int]] = []

    def push(
        _display: object,
        _scope: WorkspaceScope,
        max_attempts: int,
        *,
        attempt: int,
        run_started_monotonic: float | None,
    ) -> None:
        del run_started_monotonic
        shown.append((attempt, max_attempts))

    monkeypatch.setattr(cli_integration, "push_review_status_bar", push)
    workspace = MemoryWorkspace()
    seed_complete_corpus(workspace)
    _with_an_open_point(workspace)

    _start(workspace, mode)

    assert shown[0] == (1, allowed)


def test_a_run_resumed_in_the_middle_reviews_its_points_at_the_next_planning_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_integration, "committed_tree", lambda _root: "")
    workspace = MemoryWorkspace()
    seed_complete_corpus(workspace)
    _with_an_open_point(workspace)
    said: list[str] = []

    assert _start(workspace, phase="development", said=said) == []
    waiting = [line for line in said if "1 open point" in line]
    assert len(waiting) == 1
    assert "resumes in development" in waiting[0]
    assert "waits for the next start in planning, or a fresh start" in waiting[0]
    assert len(open_points.load(workspace).points) == 1

    assert _start(workspace, phase="planning") == [PHASE_ANALYSIS]
    assert len(open_points.load(workspace).points) == 1


def test_a_decision_left_by_the_older_version_is_reviewed_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_integration, "committed_tree", lambda _root: "tree")
    workspace = MemoryWorkspace()
    seed_complete_corpus(workspace)
    workspace.write(analysis.ANALYSIS_ARTIFACT_REL_PATH, _SENT_BACK)

    assert _start(workspace) == [PHASE_ANALYSIS]
    assert _start(workspace) == []
    assert [point.identifier for point in open_points.load(workspace).points] == ["OP-1"]


def test_a_policy_run_the_user_asked_for_repairs_open_points() -> None:
    workspace = MemoryWorkspace()
    seed_complete_corpus(workspace)
    _with_an_open_point(workspace)

    assert PHASE_REMEDIATION in _start(workspace, PolicyMode.RUN_AGENTS_ONLY)


@pytest.mark.parametrize(
    ("review_due", "status"), [(True, ReadinessStatus.OPEN_POINTS), (False, ReadinessStatus.READY)]
)
def test_a_deferred_project_check_does_not_approve_open_points(
    review_due: bool, status: ReadinessStatus
) -> None:
    finding = PolicyFinding(
        UNRUNNABLE_VERIFY_COMMAND_ID, "AGENTS.md", "no such file", "name a command that runs"
    )
    blocked = ReadinessResult(
        status=ReadinessStatus.REMEDIATION_REQUIRED, findings=[finding], review_due=review_due
    )
    resumed = PipelineState(phase="development", policy_entry_phase="planning")

    assert defer_verify_command_repair(blocked, resumed, lambda _line: None).status is status


def test_the_submission_refuses_a_decision_that_skips_an_earlier_point(tmp_path: Path) -> None:
    policy = FsWorkspace(tmp_path)
    _with_an_open_point(policy)
    open_points.begin_review(policy, follow_up=True, may_send_back=True)

    def _rules(content: str) -> set[object]:
        reply = handle_verify_md_artifact(
            MockSession(),
            MockWorkspace(tmp_path),
            {"artifact_type": analysis.ANALYSIS_ARTIFACT_TYPE, "content": content},
        )
        payload = must_mapping(json.loads(reply.content[0].text))
        return {item["rule_id"] for item in must_dict_list(payload["diagnostics"])}

    assert _rules(_SENT_BACK) == {"ANALYSIS022"}
    assert _rules(_SENT_BACK.replace("Criterion: a", "Criterion: [OP-1] a")) == {"ANALYSIS022"}
    judged = _SENT_BACK.replace("## What Came", f"{_EARLIER}## What Came")
    assert _rules(judged) == set()
