from __future__ import annotations

import functools
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ralph.agents.registry import AgentRegistry
from ralph.git._dirty_paths import list_dirty_paths
from ralph.git.subprocess_runner import run_git
from ralph.pipeline._integration_recovery_controller import (
    entry_recovery_controller,
    shared_recovery_controller,
)
from ralph.pipeline.advisory_gate import project_check_waits_for_work
from ralph.pipeline.auto_integrate import auto_integrate_after_commit, resolve_integration_target
from ralph.pipeline.auto_integrate_agent import (
    build_agent_conflict_resolver,
    build_agent_rebase_stop_resolver,
)
from ralph.pipeline.conflict_resolution.pipeline_entrypoints import run_conflict_resolution_pipeline
from ralph.pipeline.publication_gate import commit_tree
from ralph.pipeline.rebase_state import RebaseState
from ralph.project_policy.development_set_aside import (
    RestoreConflictResolver,
    development_work_set_aside,
)
from ralph.project_policy.finalization import commit_policy_changes
from ralph.project_policy.publication import AGENT_STATE_PREFIX

if TYPE_CHECKING:
    from ralph.cli.commands._load_result import _LoadResult
    from ralph.config.models import UnifiedConfig
    from ralph.display.context import DisplayContext
    from ralph.display.parallel_display import ParallelDisplay
    from ralph.pipeline.auto_integrate_resolve import ConflictResolver
    from ralph.pipeline.conflict_resolution.rebase_loop import RebaseStopResolver
    from ralph.pipeline.factory import PipelineDeps
    from ralph.workspace.scope import WorkspaceScope


PolicyRoundLanding = Callable[
    ["WorkspaceScope", "UnifiedConfig", frozenset[str] | None], Sequence[str] | None
]


def committed_tree(root: Path) -> str:
    try:
        if any(not path.startswith(AGENT_STATE_PREFIX) for path in list_dirty_paths(root)):
            return ""
        return commit_tree(root, "HEAD")
    except (OSError, RuntimeError, ValueError) as exc:
        logger.debug("the tree of the policy review could not be read: {}", exc)
        return ""


def is_tracked_file(root: Path, path: str) -> bool:
    name = path.removeprefix("./")
    try:
        listed = run_git(
            ("ls-tree", "-z", "HEAD", "--", name), cwd=root, label="policy-review:input"
        )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.debug("the input of a policy finding could not be looked up: {}", exc)
        return False
    entry, _, listed_name = listed.stdout.removesuffix("\0").partition("\t")
    return listed.returncode == 0 and " blob " in entry and listed_name == name


def round_landing(
    *,
    conflict_resolver: ConflictResolver | None,
    rebase_stop_resolver: RebaseStopResolver | None,
    restore_conflict_resolver: RestoreConflictResolver | None = None,
) -> PolicyRoundLanding:
    return functools.partial(
        _land_policy_round,
        conflict_resolver=conflict_resolver,
        rebase_stop_resolver=rebase_stop_resolver,
        restore_conflict_resolver=restore_conflict_resolver,
    )


def _resolve_restore_with_agents(
    root: Path,
    *,
    load_result: _LoadResult,
    display: ParallelDisplay,
    display_context: DisplayContext,
    pipeline_deps: PipelineDeps,
) -> bool:
    policy_bundle = load_result.policy_bundle
    scope = load_result.workspace_scope
    if policy_bundle is None or scope is None:
        return False
    try:
        target = resolve_integration_target(load_result.config, root)
        if target is None:
            return False
        controller = entry_recovery_controller(
            root, load_result.config, pipeline_deps.recovery_controller, ledger=pipeline_deps.ledger
        )
        with shared_recovery_controller(controller):
            return run_conflict_resolution_pipeline(
                root=root,
                target=target,
                config=load_result.config,
                pipeline_deps=pipeline_deps,
                workspace_scope=scope,
                policy_bundle=policy_bundle,
                display=display,
                display_context=display_context,
            )
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("could not resolve the restored development work: {}", exc)
        return False


def agent_round_landing(
    *,
    load_result: _LoadResult,
    display: ParallelDisplay,
    display_context: DisplayContext,
    pipeline_deps: PipelineDeps | None,
) -> PolicyRoundLanding:
    policy_bundle = load_result.policy_bundle
    if policy_bundle is None or pipeline_deps is None:
        return _land_policy_round
    registry = AgentRegistry.from_config(load_result.config)
    scope = load_result.workspace_scope
    return round_landing(
        conflict_resolver=build_agent_conflict_resolver(
            policy_bundle=policy_bundle,
            registry=registry,
            display=display,
            config=load_result.config,
            pipeline_deps=pipeline_deps,
            workspace_scope=scope,
            display_context=display_context,
        ),
        rebase_stop_resolver=build_agent_rebase_stop_resolver(
            policy_bundle=policy_bundle,
            registry=registry,
            display=display,
            config=load_result.config,
            pipeline_deps=pipeline_deps,
            workspace_scope=scope,
            display_context=display_context,
        ),
        restore_conflict_resolver=functools.partial(
            _resolve_restore_with_agents,
            load_result=load_result,
            display=display,
            display_context=display_context,
            pipeline_deps=pipeline_deps,
        ),
    )


ReadinessLanding = Callable[["WorkspaceScope", "UnifiedConfig"], None]


def land_readiness_commits(scope: WorkspaceScope, config: UnifiedConfig) -> None:
    try:
        auto_integrate_after_commit(config, scope, RebaseState())
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        logger.warning("landing the readiness commits failed: {}", exc)


def _land_policy_round(
    scope: WorkspaceScope,
    config: UnifiedConfig,
    pre_run_dirty: frozenset[str] | None,
    *,
    conflict_resolver: ConflictResolver | None = None,
    rebase_stop_resolver: RebaseStopResolver | None = None,
    restore_conflict_resolver: RestoreConflictResolver | None = None,
) -> tuple[str, ...]:
    refusals = commit_policy_changes(scope, pre_run_dirty)
    if refusals is None:
        logger.warning("the policy round is not landed, because its commit failed")
        return ()
    if refusals:
        return refusals
    try:
        with (
            development_work_set_aside(Path(scope.root), restore_conflict_resolver) as set_aside,
            project_check_waits_for_work(set_aside=set_aside),
        ):
            auto_integrate_after_commit(
                config,
                scope,
                RebaseState(),
                conflict_resolver=conflict_resolver,
                rebase_stop_resolver=rebase_stop_resolver,
            )
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        logger.warning("landing the policy remediation round failed: {}", exc)
    return ()
