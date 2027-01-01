from __future__ import annotations

import re

import pytest

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.language_detector import get_project_stack
from ralph.pipeline.state import PipelineState
from ralph.project_policy import agents_md, cache, markers
from ralph.project_policy.cli_integration import LoadResult, run_project_policy_readiness
from ralph.project_policy.models import (
    CommandOutcome,
    ReadinessAssessment,
    ReadinessResult,
    ReadinessStatus,
)
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests.project_policy.policy_corpus import seed_complete_corpus

_CONFIRMED = ReadinessAssessment(
    structure_complete=True, implementation_verified=True, outcome_evidence_reviewed=True
)
_NOT_CONFIRMED = ReadinessAssessment(
    structure_complete=True, implementation_verified=False, outcome_evidence_reviewed=False
)
_NOT_ASSESSED = ReadinessAssessment(structure_complete=True)
_OUTCOMES = (CommandOutcome("make verify", 0, 12.0, "hash"),)
_SENTENCE = re.compile(r"not two: .*? A structural READY is the caching gate")


def _old_block() -> str:
    scratch = MemoryWorkspace()
    agents_md.bootstrap(scratch)
    agents_md.condense_placeholder_block(scratch)
    block, changed = _SENTENCE.subn(
        "not two: structure complete=true, implementation verified=true, "
        "outcome evidence reviewed=false. A structural READY is the caching gate",
        scratch.read(markers.AGENTS_MD),
    )
    assert changed == 1
    return block


@pytest.fixture
def project() -> MemoryWorkspace:
    return _project()


def _project() -> MemoryWorkspace:
    workspace = MemoryWorkspace()
    seed_complete_corpus(workspace)
    workspace.write(markers.AGENTS_MD, _old_block())
    return workspace


def _save(
    workspace: MemoryWorkspace,
    assessment: ReadinessAssessment,
    outcomes: tuple[CommandOutcome, ...] = _OUTCOMES,
) -> None:
    cache.write_cache(
        workspace,
        get_project_stack(workspace),
        ReadinessStatus.READY,
        assessment=assessment,
        command_outcomes=outcomes,
    )


def _saved(workspace: MemoryWorkspace) -> ReadinessAssessment:
    return cache.read_cached_assessment(workspace, get_project_stack(workspace))[0]


def _start(workspace: MemoryWorkspace) -> str:
    said: list[str] = []

    def agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        raise AssertionError((phase, prompt_path, progress_check))

    assert (
        run_project_policy_readiness(
            load_result=LoadResult(
                config=UnifiedConfig(),
                workspace_scope=WorkspaceScope("/test/saved-assessment"),
                initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
                policy_bundle=None,
                run_id="run",
            ),
            display_context=make_display_context(),
            workspace_factory=lambda: workspace,
            emit_factory=said.append,
            invoke_remediation_agent_factory=lambda _workspace: agent,
            working_tree_snapshot=lambda _scope: frozenset(),
            land_readiness_commits=lambda *_args: None,
            commit_policy_updates=lambda *_args: (),
        )
        == 0
    )
    return "\n".join(line for line in said if line.startswith("readiness-assessment"))


@pytest.mark.parametrize(
    ("assessment", "shown"),
    [
        (_CONFIRMED, "Declared checks: confirmed in the last policy review."),
        (_NOT_CONFIRMED, "Declared checks: not confirmed in the last policy review."),
    ],
)
def test_a_start_keeps_and_shows_what_the_last_review_found(
    project: MemoryWorkspace, assessment: ReadinessAssessment, shown: str
) -> None:
    _save(project, assessment)

    lines = {_start(project) for _start_of_a_run in range(2)}

    assert lines == {f"readiness-assessment: Policy files: complete. {shown}"}
    assert _saved(project) == assessment


def test_a_project_without_a_review_is_not_reported_as_failed(project: MemoryWorkspace) -> None:
    _start(project)

    assert _start(project) == (
        "readiness-assessment: Policy files: complete. Whether the declared checks work has not "
        "been assessed yet; the next policy review does that."
    )
    assert _saved(project) == _NOT_ASSESSED


def test_an_overwritten_assessment_of_an_earlier_version_counts_as_not_assessed(
    project: MemoryWorkspace,
) -> None:
    _save(
        project,
        ReadinessAssessment(
            structure_complete=False,
            implementation_verified=False,
            outcome_evidence_reviewed=False,
        ),
        outcomes=(),
    )

    assert _saved(project) == _NOT_ASSESSED


def test_two_worktrees_with_different_assessments_leave_the_tracked_file_alone() -> None:
    worktrees = (_project(), _project())
    for worktree, assessment in zip(worktrees, (_CONFIRMED, _NOT_CONFIRMED), strict=True):
        _save(worktree, assessment)

    shown = {_start(worktree) for worktree in worktrees}

    assert len(shown) == 2
    assert {worktree.read(markers.AGENTS_MD) for worktree in worktrees} == {_old_block()}


def test_policy_rounds_with_different_results_write_the_same_tracked_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = f"{markers.CANONICAL_DIR}/dependency-policy.md"
    tracked: set[str] = set()
    for assessment in (_CONFIRMED, _NOT_CONFIRMED):
        worktree = _project()
        repaired = worktree.read(policy)
        worktree.remove(policy)
        finished = ReadinessResult(
            status=ReadinessStatus.READY,
            findings=[],
            assessment=assessment,
            command_outcomes=_OUTCOMES,
        )

        def finish_the_round(
            workspace: MemoryWorkspace,
            *_args: object,
            _content: str = repaired,
            _result: ReadinessResult = finished,
            **_kwargs: object,
        ) -> ReadinessResult:
            workspace.write(policy, _content)
            return _result

        monkeypatch.setattr(
            "ralph.project_policy.cli_integration.run_policy_pipeline", finish_the_round
        )

        _start(worktree)

        assert _saved(worktree) == assessment
        tracked.add(worktree.read(markers.AGENTS_MD))

    assert len(tracked) == 1


def test_a_policy_round_takes_the_values_out_of_the_tracked_file(project: MemoryWorkspace) -> None:
    assert agents_md.condense_placeholder_block(project) == []

    assert agents_md.condense_placeholder_block(project, drop_values=True) == [markers.AGENTS_MD]

    content = project.read(markers.AGENTS_MD)
    assert "Readiness reports THREE dimensions, not two:" in content
    assert "complete=" not in content
    assert "verified=" not in content
    assert agents_md.condense_placeholder_block(project, drop_values=True) == []
