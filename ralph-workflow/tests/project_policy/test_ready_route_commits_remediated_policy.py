from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline.state import PipelineState
from ralph.project_policy import analysis as policy_analysis
from ralph.project_policy import cli_integration, markers
from ralph.project_policy.models import ReadinessResult, ReadinessStatus
from ralph.project_policy.pipeline_graph import PHASE_REMEDIATION
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests.project_policy.policy_corpus import remediation_required_result, seed_complete_corpus

if TYPE_CHECKING:
    from ralph.project_policy.analysis import InvokePolicyAgent
    from ralph.workspace.protocol import Workspace

_APPROVAL = (
    "---\n"
    "type: policy_remediation_analysis_decision\n"
    "status: completed\n"
    "---\n\n"
    "## Summary\n\n"
    "- [SUM-1] Policy is sound; every committed criterion is met.\n\n"
    "## Criterion Verdicts\n\n"
    "- [PR-001] Criterion: the declared verification command resolves. "
    "Expected observation: `make verify` invokes a target. "
    "Verdict: met. Evidence: make reports the rule. "
    "Location: verification-policy.md RALPH-COMMAND.\n"
)


def _fixing_agent(workspace: Workspace) -> InvokePolicyAgent:
    def invoke(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del prompt_path, progress_check
        if phase == PHASE_REMEDIATION:
            seed_complete_corpus(workspace)
        else:
            workspace.write(policy_analysis.ANALYSIS_ARTIFACT_REL_PATH, _APPROVAL)
        return True

    return invoke


def test_a_remediation_that_ends_ready_commits_the_policy_it_rewrote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = MemoryWorkspace()
    commits: list[tuple[str, frozenset[str] | None]] = []
    emitted: list[str] = []
    root = "/test/ready-commits"
    monkeypatch.setattr(
        cli_integration,
        "run_policy_readiness_preflight",
        lambda *_args, **_kwargs: remediation_required_result(),
    )

    cli_integration.run_project_policy_readiness(
        load_result=cli_integration.LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=root, allowed_roots=[root]),
            initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="test-ready-commit",
        ),
        display_context=make_display_context(),
        workspace_factory=lambda: workspace,
        emit_factory=emitted.append,
        invoke_remediation_agent_factory=_fixing_agent,
        is_tty=lambda: False,
        working_tree_snapshot=lambda _scope: frozenset(),
        commit_policy_updates=lambda scope, dirty: commits.append((str(scope.root), dirty)),
    )

    assert any("ready" in line.lower() for line in emitted), emitted
    assert commits == [(root, frozenset())]


def _run(
    monkeypatch: pytest.MonkeyPatch,
    workspace: MemoryWorkspace,
    snapshot: frozenset[str],
    commits: list[tuple[str, frozenset[str] | None]],
    *,
    appears_first: frozenset[str] = frozenset(),
    left_dirty: frozenset[str] = frozenset(),
) -> None:
    root = "/test/ready-commits"
    before_round = snapshot | appears_first
    snapshots = iter([snapshot, before_round, before_round])
    monkeypatch.setattr(
        cli_integration,
        "run_policy_readiness_preflight",
        lambda *_args, **_kwargs: remediation_required_result(),
    )
    cli_integration.run_project_policy_readiness(
        load_result=cli_integration.LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=root, allowed_roots=[root]),
            initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="test-ready-commit",
        ),
        display_context=make_display_context(),
        workspace_factory=lambda: workspace,
        emit_factory=lambda _line: None,
        invoke_remediation_agent_factory=_fixing_agent,
        is_tty=lambda: False,
        working_tree_snapshot=lambda _scope: next(snapshots, before_round | left_dirty),
        commit_policy_updates=lambda _scope, dirty: commits.append(("", dirty)),
    )


def test_policy_files_a_finished_round_left_uncommitted_are_committed_on_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ralph_written = "docs/ralph-workflow-policy/testing-policy.md"
    user_edited = "docs/ralph-workflow-policy/linting-policy.md"
    first = MemoryWorkspace()
    commits: list[tuple[str, frozenset[str] | None]] = []
    _run(
        monkeypatch,
        first,
        frozenset(),
        commits,
        left_dirty=frozenset({ralph_written, user_edited}),
    )
    assert first.exists(markers.POLICY_REMEDIATION_WRITES_REL_PATH)

    resumed = MemoryWorkspace()
    seed_complete_corpus(resumed)
    resumed.write(
        markers.POLICY_REMEDIATION_WRITES_REL_PATH,
        first.read(markers.POLICY_REMEDIATION_WRITES_REL_PATH),
    )
    resumed.write(user_edited, resumed.read(user_edited) + "\nmy draft\n")
    commits.clear()

    _run(monkeypatch, resumed, frozenset({ralph_written, user_edited}), commits)

    assert commits
    excluded = commits[-1][1] or frozenset()
    assert ralph_written not in excluded
    assert user_edited in excluded


def test_a_policy_already_ready_at_start_still_commits_what_ralph_left_uncommitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = MemoryWorkspace()
    seed_complete_corpus(workspace)
    commits: list[tuple[str, frozenset[str] | None]] = []
    root = "/test/ready-at-start"
    monkeypatch.setattr(
        cli_integration,
        "run_policy_readiness_preflight",
        lambda *_args, **_kwargs: ReadinessResult(status=ReadinessStatus.READY, findings=[]),
    )

    cli_integration.run_project_policy_readiness(
        load_result=cli_integration.LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=root, allowed_roots=[root]),
            initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="test-ready-at-start",
        ),
        display_context=make_display_context(),
        workspace_factory=lambda: workspace,
        emit_factory=lambda _line: None,
        invoke_remediation_agent_factory=_fixing_agent,
        is_tty=lambda: False,
        working_tree_snapshot=lambda _scope: frozenset(),
        commit_policy_updates=lambda _scope, dirty: commits.append(("", dirty)),
    )

    assert commits == [("", frozenset())]


def test_a_ready_policy_whose_guard_rails_cannot_be_committed_goes_to_remediation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = MemoryWorkspace()
    seed_complete_corpus(workspace)
    root = "/test/ready-but-refused"
    reason = "tools/audit_test.sh: AWS access key"
    outcomes = iter([(reason,)])
    prompts: list[str] = []
    monkeypatch.setattr(
        cli_integration,
        "run_policy_readiness_preflight",
        lambda *_args, **_kwargs: ReadinessResult(status=ReadinessStatus.READY, findings=[]),
    )

    def _agent_factory(ws: Workspace) -> InvokePolicyAgent:
        fixing_agent = _fixing_agent(ws)

        def _agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
            prompts.append(workspace.read(prompt_path))
            return fixing_agent(phase=phase, prompt_path=prompt_path, progress_check=progress_check)

        return _agent

    cli_integration.run_project_policy_readiness(
        load_result=cli_integration.LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=root, allowed_roots=[root]),
            initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="test-ready-but-refused",
        ),
        display_context=make_display_context(),
        workspace_factory=lambda: workspace,
        emit_factory=lambda _line: None,
        invoke_remediation_agent_factory=_agent_factory,
        is_tty=lambda: False,
        working_tree_snapshot=lambda _scope: frozenset(),
        commit_policy_updates=lambda _scope, _dirty: next(outcomes, ()),
        land_policy_round=lambda _scope, _config, _dirty: (),
    )

    assert prompts
    assert reason in prompts[0]


def test_guard_rails_an_uncommitted_round_left_behind_are_ralphs_on_the_next_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = MemoryWorkspace()
    kept = "tools/audit.sh"
    rewritten = "tools/lint.sh"
    for path in (kept, rewritten, "app.txt"):
        workspace.write(path, "exit 0\n")
    commits: list[tuple[str, frozenset[str] | None]] = []
    _run(
        monkeypatch,
        workspace,
        frozenset({"app.txt"}),
        commits,
        left_dirty=frozenset({kept, rewritten, "removed.txt"}),
    )
    workspace.write(rewritten, "the user's own version\n")
    commits.clear()

    dirty = frozenset({kept, rewritten, "app.txt", "removed.txt", "user-deleted.txt"})
    _run(monkeypatch, workspace, dirty, commits)

    assert commits[-1][1] == {rewritten, "app.txt", "user-deleted.txt"}


def test_an_interrupted_round_still_records_what_the_agent_wrote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = MemoryWorkspace()
    script = "tools/audit.sh"
    snapshots = iter([frozenset[str]()] * 3)

    def _interrupted(ws: Workspace) -> InvokePolicyAgent:
        def _agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
            del phase, prompt_path, progress_check
            ws.write(script, "exit 0\n")
            raise KeyboardInterrupt

        return _agent

    monkeypatch.setattr(
        cli_integration,
        "run_policy_readiness_preflight",
        lambda *_args, **_kwargs: remediation_required_result(),
    )
    root = "/test/interrupted-round"
    with pytest.raises(KeyboardInterrupt):
        cli_integration.run_project_policy_readiness(
            load_result=cli_integration.LoadResult(
                config=UnifiedConfig(),
                workspace_scope=WorkspaceScope(root=root, allowed_roots=[root]),
                initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
                policy_bundle=None,
                run_id="test-interrupted-round",
            ),
            display_context=make_display_context(),
            workspace_factory=lambda: workspace,
            emit_factory=lambda _line: None,
            invoke_remediation_agent_factory=_interrupted,
            is_tty=lambda: False,
            working_tree_snapshot=lambda _scope: next(snapshots, frozenset({script})),
            commit_policy_updates=lambda _scope, _dirty: (),
        )

    commits: list[tuple[str, frozenset[str] | None]] = []
    _run(monkeypatch, workspace, frozenset({script}), commits)

    assert commits[-1][1] == frozenset()


def test_files_that_appear_between_rounds_belong_to_the_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = MemoryWorkspace()
    workspace.write("draft.txt", "written while analysis ran\n")
    clean = frozenset[str]()
    commits: list[tuple[str, frozenset[str] | None]] = []
    _run(monkeypatch, workspace, clean, commits, appears_first=frozenset({"draft.txt"}))

    assert commits[-1][1] == {"draft.txt"}


def test_changes_made_while_the_last_analysis_runs_belong_to_the_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = MemoryWorkspace()
    doc = "docs/ralph-workflow-policy/testing-policy.md"
    dirty: set[str] = set()
    commits: list[frozenset[str] | None] = []

    def _factory(ws: Workspace) -> InvokePolicyAgent:
        fixing_agent = _fixing_agent(ws)

        def _agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
            done = fixing_agent(phase=phase, prompt_path=prompt_path, progress_check=progress_check)
            if phase == PHASE_REMEDIATION:
                ws.write("tools/audit.sh", "exit 0\n")
                dirty.update({"tools/audit.sh", doc})
            else:
                ws.write("draft.txt", "mine\n")
                ws.write(doc, ws.read(doc) + "\nmy note\n")
                dirty.add("draft.txt")
            return done

        return _agent

    monkeypatch.setattr(
        cli_integration,
        "run_policy_readiness_preflight",
        lambda *_args, **_kwargs: remediation_required_result(),
    )
    root = "/test/edits-during-analysis"
    cli_integration.run_project_policy_readiness(
        load_result=cli_integration.LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=root, allowed_roots=[root]),
            initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="test-edits-during-analysis",
        ),
        display_context=make_display_context(),
        workspace_factory=lambda: workspace,
        emit_factory=lambda _line: None,
        invoke_remediation_agent_factory=_factory,
        is_tty=lambda: False,
        working_tree_snapshot=lambda _scope: frozenset(dirty),
        commit_policy_updates=lambda _scope, user_owned: commits.append(user_owned),
        land_policy_round=lambda _scope, _config, _dirty: (),
    )

    assert commits == [frozenset({"draft.txt", doc})]
