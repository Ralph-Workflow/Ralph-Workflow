from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from git import Repo
from rich.console import Console

import ralph.pipeline.run_loop as run_loop_module
from ralph.agents.chain import ChainManager
from ralph.agents.registry import AgentRegistry
from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.git.operations import create_commit, stage_all, write_tree
from ralph.phases import PhaseContext, handle_phase
from ralph.pipeline import runner
from ralph.pipeline.commit_executor import execute_commit_effect, get_last_commit_error
from ralph.pipeline.effects import (
    CommitEffect,
    Effect,
    EmptyCommitEffect,
    InvokeAgentEffect,
)
from ralph.pipeline.events import PipelineEvent
from ralph.policy.loader import load_policy
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests.integration._commit_review_always_loopback_invoker import (
    CommitReviewAlwaysLoopbackInvoker,
)
from tests.plan_fixtures import commit_review_markdown

if TYPE_CHECKING:
    from pytest import MonkeyPatch

    from ralph.policy.models import PolicyBundle
    from ralph.workspace.memory import MemoryWorkspace

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_pipeline_regression_scoped_commit_residue_reinvokes_commit_end_to_end": (
        "DECISION: a commit review never deletes a file from disk that HEAD or the index "
        "holds, not even a log of Ralph; the review and the commit still go through"
    ),
    "test_pipeline_cleanup_to_commit_rejects_symlink_delete_end_to_end": (
        "DECISION: a commit review never deletes a file from disk that HEAD or the index "
        "holds, not even a log of Ralph; the review and the commit still go through"
    ),
    "test_sha_bound_commit_runs_pre_commit_hook_and_a_blocking_hook_stops_the_commit": (
        "user requirement: Ralph Workflow commits strictly via Git plumbing and must never "
        "run repository commit hooks; replaced with plumbing-only hook-bypass proof"
    ),
    "test_sha_bound_commit_refuses_a_hook_mutated_tree": (
        "user requirement: Ralph Workflow commits strictly via Git plumbing and must never "
        "run repository commit hooks; replaced with direct tree-SHA mismatch refusal proof"
    ),
}

DEFAULT_POLICY_DIR = Path(__file__).parent.parent.parent / "ralph" / "policy" / "defaults"

pytestmark = [
    pytest.mark.timeout_seconds(15),
    pytest.mark.required_auto_integrate_e2e,
]

ORIGINALLY_FAILING_PATHS: tuple[str, ...] = (
    "checkpoint.json",
    ".agent/raw/opencode.log",
    ".agent/tmp/mcp-server.log",
)

INNOCENT_SYMLINK = "innocent_link"
INNOCENT_SYMLINK_TARGET = "some_real_file.txt"
FIRST_COMMIT_SCOPE = "src/first_scope.py"
SECOND_COMMIT_SCOPE = "src/second_scope.py"

EXPECTED_GITIGNORE_FRAGMENTS: tuple[str, ...] = (
    ".agent/",
    "/checkpoint.json",
)

EXPECTED_GIT_EXCLUDE_FRAGMENTS: tuple[str, ...] = (
    ".agent/raw/",
    ".agent/tmp/",
    ".agent/completion_seen_*.json",
    "/checkpoint.json",
)


def _resolve_tree_sha_from_workspace(workspace: FsWorkspace) -> str | None:
    context_path = Path(workspace.root) / ".agent" / "tmp" / "commit_review_context.json"
    if context_path.exists():
        try:
            import json

            data = json.loads(context_path.read_text(encoding="utf-8"))
            tree_sha = data.get("tree_sha")
            if isinstance(tree_sha, str) and tree_sha:
                return tree_sha
        except (OSError, ValueError, KeyError, AttributeError):
            pass

    repo_path = Path(workspace.root)
    if (repo_path / ".git").exists():
        try:
            from ralph.config.bootstrap import (
                auto_seed_default_git_exclude,
                auto_seed_default_gitignore,
            )
            from ralph.git.commit_review import untrack_engine_internal_files
            from ralph.git.proposal_seal import seal_pending
            from ralph.phases.commit_review import is_log_or_checkpoint_of_ralph

            untrack_engine_internal_files(repo_path, is_log_or_checkpoint_of_ralph)
            auto_seed_default_gitignore(repo_path)
            auto_seed_default_git_exclude(repo_path)
            return seal_pending(repo_path, "run", 1).tree_sha
        except (OSError, ValueError, KeyError, AttributeError, RuntimeError):
            pass
    return None


def _write_commit_review_artifact(workspace: FsWorkspace, content: dict[str, object]) -> None:
    raw_actions = content["actions"]
    actions = [
        (action["action"], action.get("path", action.get("pattern", ""))) for action in raw_actions
    ]
    tree_sha = content.get("tree_sha")
    if tree_sha is None:
        tree_sha = _resolve_tree_sha_from_workspace(workspace)
    path = Path(workspace.root) / ".agent" / "artifacts" / "commit_review.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        commit_review_markdown(actions, tree_sha=str(tree_sha) if tree_sha else None),
        encoding="utf-8",
    )


def _write_commit_message_artifacts(
    repo_root: Path, subject: str, *, files: tuple[str, ...] = ()
) -> None:
    artifact_path = repo_root / ".agent" / "artifacts" / "commit_message.md"
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    artifact_path.write_text(
        "\n".join(
            (
                "---",
                "type: commit",
                f"subject: {subject}",
                "---",
                "## Body Summary",
                "- [BS-1] Complete the requested repository change.",
                "## Body Details",
                "- [BD-1] The scoped implementation and focused verification are complete.",
                *(
                    ["## Files", *(f"- [F{index}] {path}" for index, path in enumerate(files, 1))]
                    if files
                    else []
                ),
                "",
            )
        ),
        encoding="utf-8",
    )


def _track_and_commit(repo_root: Path, rel_paths: tuple[str, ...] | list[str] | str) -> None:
    paths = [rel_paths] if isinstance(rel_paths, str) else list(rel_paths)
    repo = Repo(repo_root)
    try:
        repo.index.add(paths)
        repo.index.commit("track " + ", ".join(paths))
    finally:
        repo.close()


@pytest.fixture
def engine_internal_workspace_with_symlink(tmp_git_repo: Path) -> FsWorkspace:
    root_checkpoint = tmp_git_repo / "checkpoint.json"
    root_checkpoint.write_text('{"phase": "development"}')
    raw_log = tmp_git_repo / ".agent" / "raw" / "opencode.log"
    raw_log.parent.mkdir(parents=True, exist_ok=True)
    raw_log.write_text("log content\n")
    tmp_log = tmp_git_repo / ".agent" / "tmp" / "mcp-server.log"
    tmp_log.parent.mkdir(parents=True, exist_ok=True)
    tmp_log.write_text("mcp log\n")
    _track_and_commit(
        tmp_git_repo,
        (
            "checkpoint.json",
            ".agent/raw/opencode.log",
            ".agent/tmp/mcp-server.log",
        ),
    )
    first_scope = tmp_git_repo / FIRST_COMMIT_SCOPE
    second_scope = tmp_git_repo / SECOND_COMMIT_SCOPE
    first_scope.parent.mkdir(parents=True, exist_ok=True)
    first_scope.write_text("initial first scope\n", encoding="utf-8")
    second_scope.write_text("initial second scope\n", encoding="utf-8")
    _track_and_commit(tmp_git_repo, (FIRST_COMMIT_SCOPE, SECOND_COMMIT_SCOPE))
    first_scope.write_text("updated first scope\n", encoding="utf-8")
    second_scope.write_text("updated second scope\n", encoding="utf-8")

    real_file = tmp_git_repo / INNOCENT_SYMLINK_TARGET
    real_file.write_text("I am the symlink target, not a deletable tracked file\n")
    innocent = tmp_git_repo / INNOCENT_SYMLINK
    innocent.symlink_to(real_file)

    (tmp_git_repo / ".agent" / "artifacts").mkdir(parents=True, exist_ok=True)

    return FsWorkspace(tmp_git_repo)


@lru_cache(maxsize=1)
def _default_policy_bundle() -> PolicyBundle:
    return load_policy(DEFAULT_POLICY_DIR)


def _config() -> UnifiedConfig:
    return UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}})


def _install_runner_display_context(monkeypatch: MonkeyPatch) -> None:
    console = Console(record=True, force_terminal=False, width=120, color_system=None)
    ctx = make_display_context(
        console=console,
        force_width=120,
    )
    monkeypatch.setattr(runner, "make_display_context", lambda **_kwargs: ctx)


def _stub_prompt_materialization(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "materialize_prepared_prompt", lambda *args, **kwargs: None)
    monkeypatch.setattr(runner, "materialize_prompt_for_phase", lambda *args, **kwargs: "noop")
    monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", lambda *args, **kwargs: None)


def _resolved_integration_verdict(*_args: object, write_back: object = None) -> SimpleNamespace:
    return SimpleNamespace(dispatch_allowed=True)


@pytest.fixture(autouse=True)
def _stub_integration_verdict(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "inspect_integration_resolution", _resolved_integration_verdict)
    monkeypatch.setattr(
        run_loop_module,
        "inspect_integration_resolution",
        _resolved_integration_verdict,
    )


def test_pipeline_regression_scoped_commit_residue_reinvokes_commit_end_to_end(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
    memory_workspace: MemoryWorkspace,
    engine_internal_workspace_with_symlink: FsWorkspace,
) -> None:
    repo_root = Path(engine_internal_workspace_with_symlink.root)
    policy_bundle = _default_policy_bundle()

    initial_reflog_shas = _head_log_unique_shas(repo_root)

    for rel_path in ORIGINALLY_FAILING_PATHS:
        assert (repo_root / rel_path).exists(), (
            f"Pre-condition failed: {rel_path!r} must exist before cleanup runs"
        )

    _write_commit_review_artifact(
        engine_internal_workspace_with_symlink,
        {
            "verdict": "approve",
            "actions": [
                {"action": "delete_file", "path": path} for path in ORIGINALLY_FAILING_PATHS
            ],
        },
    )
    invoker = CommitReviewAlwaysLoopbackInvoker(memory_workspace)

    saved_states: list[object] = []
    commit_agent_invocations: list[str] = []

    def fake_execute_effect(
        effect: Effect,
        _config: UnifiedConfig,
        _workspace_scope: WorkspaceScope,
    ) -> PipelineEvent:
        if isinstance(effect, InvokeAgentEffect):
            invoker.invoke(effect.agent_name, effect.phase)
            return PipelineEvent.AGENT_SUCCESS
        if isinstance(effect, CommitEffect):
            return runner.execute_commit_effect(
                effect,
                create_commit,
                stage_all,
                repo_root,
            )
        if isinstance(effect, EmptyCommitEffect):
            return (
                PipelineEvent.AGENT_SUCCESS
                if effect.phase_role == "commit_review"
                else PipelineEvent.COMMIT_SUCCESS
            )
        msg = f"Unexpected effect type: {type(effect)!r}"
        raise AssertionError(msg)

    cleanup_phases = {
        "development_commit_review",
        "development_final_commit_review",
    }

    def fake_phase_event_after_agent_run(
        *,
        effect: InvokeAgentEffect,
        config: UnifiedConfig,
        policy_bundle: PolicyBundle,
        workspace: FsWorkspace,
        **_kwargs: object,
    ) -> PipelineEvent:
        if effect.phase in cleanup_phases:
            ctx = PhaseContext.model_construct(
                workspace=workspace,
                registry=AgentRegistry.from_config(config),
                chain_manager=ChainManager(policy_bundle.agents),
                pipeline_policy=policy_bundle.pipeline,
                agents_policy=policy_bundle.agents,
                artifacts_policy=policy_bundle.artifacts,
                config=config,
            )
            events = handle_phase(effect, ctx)
            return events[0] if events else PipelineEvent.AGENT_SUCCESS
        if effect.phase in ("development_commit", "development_final_commit"):
            commit_agent_invocations.append(effect.phase)
            _write_commit_message_artifacts(
                repo_root,
                "fix(commit): harden cleanup -> commit transition end-to-end",
            )
            ctx = PhaseContext.model_construct(
                workspace=workspace,
                registry=AgentRegistry.from_config(config),
                chain_manager=ChainManager(policy_bundle.agents),
                pipeline_policy=policy_bundle.pipeline,
                agents_policy=policy_bundle.agents,
                artifacts_policy=policy_bundle.artifacts,
                config=config,
            )
            events = handle_phase(effect, ctx)
            return events[0] if events else PipelineEvent.AGENT_SUCCESS
        commit_event_for = getattr(invoker, "commit_event_for", None)
        if callable(commit_event_for):
            return commit_event_for(effect.phase)
        return PipelineEvent.AGENT_SUCCESS

    def capture_saved_state(state: object, *_args: object, **_kwargs: object) -> None:
        saved_states.append(state)

    monkeypatch.setattr(runner, "resolve_workspace_scope", lambda: WorkspaceScope(repo_root))
    monkeypatch.setattr(runner, "load_policy_or_die", lambda _path: policy_bundle)
    _stub_prompt_materialization(monkeypatch)
    monkeypatch.setattr(runner, "execute_effect", fake_execute_effect)
    monkeypatch.setattr(
        runner,
        "execute_effect_with_optional_display",
        lambda effect, config, workspace_scope, **_kwargs: fake_execute_effect(
            effect, config, workspace_scope
        ),
    )
    monkeypatch.setattr(runner, "phase_event_after_agent_run", fake_phase_event_after_agent_run)
    monkeypatch.setattr(runner.ckpt, "save", capture_saved_state)
    _install_runner_display_context(monkeypatch)

    result = runner.run(
        _config(),
        verbosity=Verbosity.QUIET,
        counter_overrides={"iteration": 1},
    )

    assert result == 0, (
        f"Pipeline did not exit cleanly (rc={result}); the originally-failing "
        "paths must clean up via the runtime-artifact allowlist end-to-end."
    )

    assert invoker.count_for("development_commit_review") >= 1, (
        "CommitReviewAlwaysLoopbackInvoker must have been invoked for "
        "development_commit_review at least once."
    )

    for rel_path in ORIGINALLY_FAILING_PATHS:
        assert (repo_root / rel_path).exists(), f"{rel_path!r} is tracked and must stay on disk"

    innocent_link = repo_root / INNOCENT_SYMLINK
    assert innocent_link.is_symlink(), (
        "The innocent symlink MUST still be a symlink (preserved, not "
        "deleted-as-target and not deleted-as-symlink)."
    )
    assert innocent_link.resolve() == (repo_root / INNOCENT_SYMLINK_TARGET).resolve(), (
        "The innocent symlink MUST still point to its original target."
    )
    assert (repo_root / INNOCENT_SYMLINK_TARGET).exists(), (
        "The symlink's target file MUST NOT be deleted as a side effect."
    )

    gitignore_text = (repo_root / ".gitignore").read_text()
    for fragment in EXPECTED_GITIGNORE_FRAGMENTS:
        assert fragment in gitignore_text, (
            f"Expected {fragment!r} in auto-seeded .gitignore, got:\n{gitignore_text}"
        )

    exclude_text = (repo_root / ".git" / "info" / "exclude").read_text()
    for fragment in EXPECTED_GIT_EXCLUDE_FRAGMENTS:
        assert fragment in exclude_text, (
            f"Expected {fragment!r} in auto-seeded .git/info/exclude, got:\n{exclude_text}"
        )

    final_reflog_shas = _head_log_unique_shas(repo_root)
    new_reflog_shas = final_reflog_shas - initial_reflog_shas
    assert new_reflog_shas, (
        f"Repo.head.log shows NO new commit was created: pre-run SHAs="
        f"{sorted(initial_reflog_shas)}, post-run SHAs={sorted(final_reflog_shas)}. "
        "The execute_commit_effect call must actually stage and commit "
        "changes via real git so the cleanup -> commit transition is "
        "observed by the reflog."
    )

    assert commit_agent_invocations == ["development_commit"], (
        "The exact-scope contract commits the complete live changed set in one invocation."
    )
    _assert_worktree_is_clean(repo_root)

    new_commit_tree_paths = _newest_commit_tree_paths(repo_root)
    for rel_path in ORIGINALLY_FAILING_PATHS:
        assert rel_path not in new_commit_tree_paths, (
            f"Deleted tracked file {rel_path!r} must NOT appear in the new "
            f"commit's tree; got paths: {sorted(new_commit_tree_paths)}"
        )

    final_state = saved_states[-1]
    assert getattr(final_state, "phase", None) == "complete", (
        f"Pipeline must terminate at 'complete', got {getattr(final_state, 'phase', None)!r}. "
        "Entering 'failed_terminal' would mean a PhaseFailureEvent was emitted."
    )


def _submit_symlink_review_artifact(workspace: FsWorkspace, submission_index: int) -> None:
    if submission_index == 1:
        actions: list[dict[str, str]] = [
            {"action": "delete_file", "path": path} for path in ORIGINALLY_FAILING_PATHS
        ] + [{"action": "delete_file", "path": INNOCENT_SYMLINK}]
    else:
        actions = []
    _write_commit_review_artifact(
        workspace,
        {
            "verdict": "approve",
            "actions": actions,
        },
    )


def test_pipeline_cleanup_to_commit_rejects_symlink_delete_end_to_end(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
    memory_workspace: MemoryWorkspace,
    engine_internal_workspace_with_symlink: FsWorkspace,
) -> None:
    repo_root = Path(engine_internal_workspace_with_symlink.root)
    policy_bundle = _default_policy_bundle()

    initial_reflog_shas = _head_log_unique_shas(repo_root)

    for rel_path in ORIGINALLY_FAILING_PATHS:
        assert (repo_root / rel_path).exists(), (
            f"Pre-condition failed: {rel_path!r} must exist before cleanup runs"
        )
    assert (repo_root / INNOCENT_SYMLINK).is_symlink(), (
        f"Pre-condition failed: {INNOCENT_SYMLINK!r} must be a symlink before cleanup runs"
    )

    invoker = CommitReviewAlwaysLoopbackInvoker(memory_workspace)
    saved_states: list[object] = []

    def fake_execute_effect(
        effect: Effect,
        _config: UnifiedConfig,
        _workspace_scope: WorkspaceScope,
    ) -> PipelineEvent:
        if isinstance(effect, InvokeAgentEffect):
            invoker.invoke(effect.agent_name, effect.phase)
            if effect.phase in cleanup_phases:
                _submit_symlink_review_artifact(
                    engine_internal_workspace_with_symlink,
                    invoker.count_for(effect.phase),
                )
            return PipelineEvent.AGENT_SUCCESS
        if isinstance(effect, CommitEffect):
            return runner.execute_commit_effect(
                effect,
                create_commit,
                stage_all,
                repo_root,
            )
        if isinstance(effect, EmptyCommitEffect):
            return (
                PipelineEvent.AGENT_SUCCESS
                if effect.phase_role == "commit_review"
                else PipelineEvent.COMMIT_SUCCESS
            )
        msg = f"Unexpected effect type: {type(effect)!r}"
        raise AssertionError(msg)

    cleanup_phases = {
        "development_commit_review",
        "development_final_commit_review",
    }

    def fake_phase_event_after_agent_run(
        *,
        effect: InvokeAgentEffect,
        config: UnifiedConfig,
        policy_bundle: PolicyBundle,
        workspace: FsWorkspace,
        **_kwargs: object,
    ) -> PipelineEvent:
        if effect.phase in cleanup_phases:
            ctx = PhaseContext.model_construct(
                workspace=workspace,
                registry=AgentRegistry.from_config(config),
                chain_manager=ChainManager(policy_bundle.agents),
                pipeline_policy=policy_bundle.pipeline,
                agents_policy=policy_bundle.agents,
                artifacts_policy=policy_bundle.artifacts,
                config=config,
            )
            events = handle_phase(effect, ctx)
            return events[0] if events else PipelineEvent.AGENT_SUCCESS
        if effect.phase in {"development_commit", "development_final_commit"}:
            _write_commit_message_artifacts(
                repo_root,
                "fix(commit): cleanup rejects symlink deletes end-to-end",
            )
            ctx = PhaseContext.model_construct(
                workspace=workspace,
                registry=AgentRegistry.from_config(config),
                chain_manager=ChainManager(policy_bundle.agents),
                pipeline_policy=policy_bundle.pipeline,
                agents_policy=policy_bundle.agents,
                artifacts_policy=policy_bundle.artifacts,
                config=config,
            )
            events = handle_phase(effect, ctx)
            return events[0] if events else PipelineEvent.AGENT_SUCCESS
        commit_event_for = getattr(invoker, "commit_event_for", None)
        if callable(commit_event_for):
            return commit_event_for(effect.phase)
        return PipelineEvent.AGENT_SUCCESS

    def capture_saved_state(state: object, *_args: object, **_kwargs: object) -> None:
        saved_states.append(state)

    monkeypatch.setattr(runner, "resolve_workspace_scope", lambda: WorkspaceScope(repo_root))
    monkeypatch.setattr(runner, "load_policy_or_die", lambda _path: policy_bundle)
    _stub_prompt_materialization(monkeypatch)
    monkeypatch.setattr(runner, "execute_effect", fake_execute_effect)
    monkeypatch.setattr(
        runner,
        "execute_effect_with_optional_display",
        lambda effect, config, workspace_scope, **_kwargs: fake_execute_effect(
            effect, config, workspace_scope
        ),
    )
    monkeypatch.setattr(runner, "phase_event_after_agent_run", fake_phase_event_after_agent_run)
    monkeypatch.setattr(runner.ckpt, "save", capture_saved_state)
    _install_runner_display_context(monkeypatch)

    result = runner.run(
        _config(),
        verbosity=Verbosity.QUIET,
        counter_overrides={"iteration": 1},
    )

    assert result == 0, (
        f"Pipeline did not exit cleanly (rc={result}); the symlink delete "
        "rejection must NOT break the cleanup -> commit transition."
    )

    assert invoker.count_for("development_commit_review") >= 1, (
        "CommitReviewAlwaysLoopbackInvoker must have been invoked for "
        "development_commit_review at least once."
    )

    assert invoker.count_for("development_commit_review") >= 2, (
        "The refused symlink delete must loop the batch back to commit review: "
        "a rejected action never advances to the commit, so the reviewer has "
        "to submit a corrected artifact before the batch advances."
    )

    for rel_path in ORIGINALLY_FAILING_PATHS:
        assert (repo_root / rel_path).exists(), f"{rel_path!r} is tracked and must stay on disk"

    innocent_link = repo_root / INNOCENT_SYMLINK
    assert innocent_link.is_symlink(), (
        "Pipeline must surface the symlink-delete rejection: the innocent "
        "symlink MUST still be a symlink (NOT deleted-as-symlink, NOT "
        "deleted-as-target)."
    )
    assert innocent_link.resolve() == (repo_root / INNOCENT_SYMLINK_TARGET).resolve(), (
        "The innocent symlink MUST still point to its original target "
        "after the pipeline rejects the symlink delete attempt."
    )
    assert (repo_root / INNOCENT_SYMLINK_TARGET).exists(), (
        "The symlink's target file MUST NOT be deleted as a side effect "
        "of the symlink-delete rejection."
    )

    final_reflog_shas = _head_log_unique_shas(repo_root)
    new_reflog_shas = final_reflog_shas - initial_reflog_shas
    assert new_reflog_shas, (
        f"Repo.head.log shows NO new commit was created: pre-run SHAs="
        f"{sorted(initial_reflog_shas)}, post-run SHAs={sorted(final_reflog_shas)}. "
        "The execute_commit_effect call must still create a real commit "
        "even when one delete_file action surfaces a symlink rejection."
    )

    new_commit_tree_paths = _newest_commit_tree_paths(repo_root)
    for rel_path in ORIGINALLY_FAILING_PATHS:
        assert rel_path not in new_commit_tree_paths, (
            f"Deleted tracked file {rel_path!r} must NOT appear in the new "
            f"commit's tree; got paths: {sorted(new_commit_tree_paths)}"
        )

    final_state = saved_states[-1]
    assert getattr(final_state, "phase", None) == "complete", (
        f"Pipeline must terminate at 'complete', got {getattr(final_state, 'phase', None)!r}. "
        "A symlink-delete rejection must NOT cause failed_terminal; the "
        "best-effort _apply_safe_deletes try/except absorbs it as a WARNING."
    )


def _install_hook(repo_root: Path, name: str, script: str) -> None:
    hook = repo_root / ".git" / "hooks" / name
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(script, encoding="utf-8")
    hook.chmod(0o755)


def _approved_repo(repo_root: Path) -> tuple[str, str]:
    readme = repo_root / "README.md"
    readme.write_text("approved change\n", encoding="utf-8")
    repo = Repo(repo_root)
    try:
        repo.index.add(["README.md"])
        head_sha = repo.head.commit.hexsha
    finally:
        repo.close()
    return write_tree(repo_root), head_sha


def _commit_history_shas(repo_root: Path) -> list[str]:
    repo = Repo(repo_root)
    try:
        return [entry.hexsha for entry in repo.iter_commits("HEAD")]
    finally:
        repo.close()


def test_sha_bound_commit_uses_plumbing_and_ignores_blocking_pre_commit_hook(
    tmp_git_repo: Path,
) -> None:
    repo_root = tmp_git_repo
    approved_tree, head_before = _approved_repo(repo_root)
    sentinel = repo_root / ".git" / "hook-ran-sentinel"
    for hook_name in ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"):
        _install_hook(
            repo_root,
            hook_name,
            f"#!/bin/sh\nprintf '%s\\n' '{hook_name}' >> '{sentinel}'\nexit 1\n",
        )
    _write_commit_message_artifacts(repo_root, "feat: plumbing ignores all commit hooks")

    message_file = repo_root / ".agent" / "artifacts" / "commit_message.md"
    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file), expected_tree_sha=approved_tree),
        repo_root,
    )

    assert event == PipelineEvent.COMMIT_SUCCESS
    assert not sentinel.exists(), "Git plumbing commits must never execute git hooks"
    history = _commit_history_shas(repo_root)
    assert len(history) == 2
    assert history[-1] == head_before
    repo = Repo(repo_root)
    try:
        assert repo.head.commit.tree.hexsha == approved_tree
    finally:
        repo.close()


def test_create_commit_uses_plumbing_and_never_runs_git_hooks(tmp_git_repo: Path) -> None:
    from ralph.git.commit_result import CommitCreationStatus
    from ralph.git.operations import create_commit

    repo_root = tmp_git_repo
    approved_tree, head_before = _approved_repo(repo_root)
    sentinel = repo_root / ".git" / "hook-ran-sentinel"
    for hook_name in ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"):
        _install_hook(
            repo_root,
            hook_name,
            f"#!/bin/sh\nprintf '%s\\n' '{hook_name}' >> '{sentinel}'\nexit 1\n",
        )

    result = create_commit(
        repo_root,
        "feat: direct create_commit plumbing ignores all commit hooks",
        expected_head=head_before,
    )

    assert result.status is CommitCreationStatus.CREATED
    assert result.sha is not None
    assert not sentinel.exists(), "create_commit must never execute git hooks"
    repo = Repo(repo_root)
    try:
        assert repo.head.commit.hexsha == result.sha
        assert repo.head.commit.tree.hexsha == approved_tree
    finally:
        repo.close()


def test_sha_bound_commit_refuses_mismatched_staged_tree(tmp_git_repo: Path) -> None:
    repo_root = tmp_git_repo
    approved_tree, head_before = _approved_repo(repo_root)
    (repo_root / "smuggled.txt").write_text("smuggled\n", encoding="utf-8")
    _write_commit_message_artifacts(repo_root, "feat: mismatched tree")

    message_file = repo_root / ".agent" / "artifacts" / "commit_message.md"
    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file), expected_tree_sha=approved_tree),
        repo_root,
    )

    assert event == PipelineEvent.COMMIT_FAILURE
    assert _commit_history_shas(repo_root) == [head_before], (
        "A tree that differs from the approved SHA must never be committed."
    )
    repo = Repo(repo_root)
    try:
        assert repo.head.commit.hexsha == head_before
        assert "smuggled.txt" not in repo.head.commit.tree
    finally:
        repo.close()
    last_error = get_last_commit_error()
    assert last_error is not None
    assert "COMMIT_TREE_SHA_MISMATCH" in last_error, (
        f"The refusal must carry the machine-readable mismatch code, got: {last_error!r}"
    )


def test_sha_bound_commit_publishes_the_approved_tree(tmp_git_repo: Path) -> None:
    repo_root = tmp_git_repo
    approved_tree, head_before = _approved_repo(repo_root)
    _write_commit_message_artifacts(repo_root, "feat: approved tree")

    message_file = repo_root / ".agent" / "artifacts" / "commit_message.md"
    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file), expected_tree_sha=approved_tree),
        repo_root,
    )

    assert event == PipelineEvent.COMMIT_SUCCESS
    history = _commit_history_shas(repo_root)
    assert len(history) == 2, f"Exactly one commit must land, got: {history}"
    assert history[-1] == head_before
    repo = Repo(repo_root)
    try:
        assert repo.head.commit.tree.hexsha == approved_tree
    finally:
        repo.close()


def _assert_worktree_is_clean(repo_root: Path) -> None:
    repo = Repo(repo_root)
    try:
        assert not repo.git.status("--porcelain"), (
            "The second scoped commit must leave no residual worktree changes when the pipeline completes."
        )
    finally:
        repo.close()


def _newest_commit_tree_paths(repo_root: Path) -> set[str]:
    repo = Repo(repo_root)
    try:
        newest = repo.head.commit
        paths: set[str] = set()
        for blob in newest.tree.traverse():
            if blob.type == "blob":
                paths.add(blob.path)
        return paths
    finally:
        repo.close()


def _head_log_unique_shas(repo_root: Path) -> set[str]:
    repo = Repo(repo_root)
    try:
        return {entry.newhexsha for entry in repo.head.log()}
    finally:
        repo.close()
