from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ralph.agents.chain import ChainManager, DrainNotBoundError
from ralph.agents.invoke import AgentInvocationError, _clear_session_completion_sentinel
from ralph.agents.timeout_clock import SystemClock
from ralph.cli.commands._load_result import LoadResult
from ralph.display.parallel_display import resolve_active_display
from ralph.executor.process import ProcessRunOptions, run_process
from ralph.git._dirty_paths import list_dirty_paths
from ralph.language_detector import get_project_stack
from ralph.pipeline.agent_entry_point import AgentEntryPoint
from ralph.pipeline.attempt_runner import (
    build_entry_point_recovery_controller,
    register_entry_point,
    registered_entry_points,
    run_agent_attempt,
    run_chain_attempt,
)
from ralph.pipeline.attempt_runner_deps import (
    AttemptRunnerDeps,
    current_effect_runner,
)
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.factory import DefaultPipelineFactory, PipelineDeps
from ralph.pipeline.rebase_state import RebaseState
from ralph.pipeline.state import PipelineState
from ralph.project_policy import _prompt_ui
from ralph.project_policy import _remediation_writes as remediation_writes
from ralph.project_policy import _schema_upgrade as policy_schema_upgrade
from ralph.project_policy import agents_md as policy_agents_md
from ralph.project_policy import evidence as policy_evidence
from ralph.project_policy import finalization as policy_finalization
from ralph.project_policy import markers as policy_markers
from ralph.project_policy import models as policy_models
from ralph.project_policy import remediation as policy_remediation
from ralph.project_policy import validators as policy_validators
from ralph.project_policy.capture_probe import probe_rejected_capture
from ralph.project_policy.integration_recovery import recover_interrupted_integration
from ralph.project_policy.open_points import review_waits
from ralph.project_policy.pipeline_capture import pipeline_capture_kept
from ralph.project_policy.pipeline_driver import run_policy_pipeline
from ralph.project_policy.pipeline_graph import (
    DEFAULT_ANALYSIS_CAP,
    DEFAULT_MAX_REMEDIATION_ATTEMPTS,
    PHASE_ANALYSIS,
    PHASE_REMEDIATION,
)
from ralph.project_policy.policy_mode import PolicyMode
from ralph.project_policy.preflight import run_policy_readiness_preflight, why_remediation_starts
from ralph.project_policy.publication import refusal_report, uncommitted_wiring_report
from ralph.project_policy.readiness_catchup import CatchupFactory, catchup_during_readiness
from ralph.project_policy.reset import reset_policy_state
from ralph.project_policy.resumed_development import gaps_that_wait
from ralph.project_policy.round_landing import (
    PolicyRoundLanding,
    ReadinessLanding,
    agent_round_landing,
    committed_tree,
    is_tracked_file,
)
from ralph.project_policy.round_landing import (
    land_readiness_commits as default_land_readiness_commits,
)
from ralph.project_policy.round_recorder import RoundRecorder
from ralph.project_policy.status_bar import (
    push_readiness_assessment_status_bar,
    push_remediation_status_bar,
    push_review_status_bar,
    remediation_status_bar_session,
)
from ralph.project_policy.verify_command import (
    defer_verify_command_repair,
    emit_missing_project_check,
    readiness_line,
)
from ralph.recovery.attempt_outcome_kind import AttemptOutcomeKind
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from ralph.cli.commands._load_result import _LoadResult
    from ralph.config.models import AgentConfig, UnifiedConfig
    from ralph.display.context import DisplayContext
    from ralph.display.parallel_display import ParallelDisplay
    from ralph.language_detector.models import ProjectStack
    from ralph.pipeline.attempt_result import AttemptResult
    from ralph.project_policy.analysis import InvokePolicyAgent
    from ralph.project_policy.finalization import PolicyCommit
    from ralph.project_policy.models import ReadinessResult
    from ralph.recovery.controller import RecoveryController
    from ralph.workspace.protocol import Workspace
    from ralph.workspace.scope import WorkspaceScope


_EXIT_SUCCESS: int = 0

_EXIT_PREFLIGHT: int = 2


def _resolve_effect_runner(
    target: InvokeAgentEffect | AgentConfig,
    *args: object,
    **kwargs: object,
) -> object:
    return current_effect_runner()(target, *args, **kwargs)


execute_agent_effect = _resolve_effect_runner


EmitFn = Callable[[str], None]
WorkingTreeSnapshot = Callable[["WorkspaceScope"], frozenset[str]]

_SETUP_ESTIMATE: str = "roughly 30 minutes"

_MAX_PROMPT_ROUNDS: int = 8

_CHOICE_ADOPT: str = "adopt"
_CHOICE_KEEP: str = "keep"
_CHOICE_EXPLAIN: str = "explain"
_CHOICE_UPGRADE: str = "upgrade"
_CHOICE_FREEZE: str = "freeze"

_INIT_PANEL: str = (
    "AGENTS.md already contains agent instructions, so this repository may "
    "already have a process of its own.\n\n"
    "Adopting Ralph Workflow's managed policy is a ONE-TIME setup that runs "
    "before your first task. Ralph Workflow seeds the core policy files under "
    f"{policy_markers.CANONICAL_DIR} — testing, type checking, linting, "
    "dependencies, verification, agents, clean code, documentation, security, "
    "architecture — plus any that apply to your stack, then an agent fills "
    "each one in against your actual codebase. Expect "
    f"{_SETUP_ESTIMATE} of agent work and a meaningful token spend.\n\n"
    "The result is plain markdown checked into your repository. It guides any "
    "AI coding assistant that reads AGENTS.md — Claude Code, Cursor, and the "
    "rest — not just Ralph Workflow runs.\n\n"
    "Your choices:\n\n"
    "  • Adopt Ralph Workflow's managed policy. Pick this if you are not an "
    "experienced software developer, or if you are not confident that your "
    "current process already covers testing, review, and verification. Your "
    "existing AGENTS.md content is preserved byte-for-byte — Ralph Workflow "
    "only appends a managed block.\n"
    "  • Keep my existing policy. Pick this if you already have a strong "
    "engineering process in place and know it holds. AGENTS.md is left "
    "untouched, an opt-out marker is written, and policy enforcement stays "
    "off for this repository."
)

_INIT_QUESTION: str = "What should Ralph Workflow do about this repository's policy?"

_INIT_CHOICES: tuple[_prompt_ui.PromptChoice, ...] = (
    _prompt_ui.PromptChoice(
        key=_CHOICE_ADOPT,
        title=f"Adopt Ralph Workflow's managed policy (one-time setup, {_SETUP_ESTIMATE})",
        description="Best choice if you are not an experienced developer.",
    ),
    _prompt_ui.PromptChoice(
        key=_CHOICE_KEEP,
        title="Keep my existing policy (no setup, no enforcement)",
        description="For teams whose engineering process is already strong.",
    ),
    _prompt_ui.PromptChoice(
        key=_CHOICE_EXPLAIN,
        title="What exactly does Ralph Workflow's policy contain?",
        description="Lists the files that would be created. Writes nothing.",
    ),
)

_SCHEMA_QUESTION: str = "What should Ralph Workflow do with these policy files?"


def _default_is_tty() -> bool:
    return _prompt_ui.default_is_tty()


def _ask(
    select: _prompt_ui.SelectFn,
    emit: EmitFn,
    question: str,
    choices: Sequence[_prompt_ui.PromptChoice],
    default: str,
    *,
    fallback_notice: str,
) -> str:
    try:
        return select(question, choices, default)
    except (EOFError, OSError, RuntimeError, ValueError) as exc:
        logger.debug("policy prompt failed (non-fatal): {}", exc)
        emit(fallback_notice)
        return default


def _policy_contents_detail(workspace: Workspace) -> str:
    core = "\n".join(
        f"  • {policy_markers.CANONICAL_DIR}{name}" for name in policy_markers.CORE_POLICY_FILES
    )
    stack = get_project_stack(workspace)
    requirements = policy_evidence.conditional_domain_requirements(workspace, stack)
    conditional = [
        f"  • {policy_markers.CANONICAL_DIR}{name}"
        for domain, name in policy_markers.CONDITIONAL_POLICY_FILES.items()
        if requirements[domain][0]
    ]
    detail = (
        "Ralph Workflow would create these core policy files, one per "
        f"quality domain every software project needs:\n\n{core}\n"
    )
    if conditional:
        detail += (
            "\nPlus these, because this project's code shows it needs "
            "them:\n\n" + "\n".join(conditional) + "\n"
        )
    return (
        detail + "\nEach file starts as a template and is filled in against "
        "your codebase: your real build, test, and lint commands, your "
        "frameworks, your exceptions. That authoring pass is the "
        f"{_SETUP_ESTIMATE} of one-time agent work."
    )


def _maybe_offer_inline_policy_skip(
    workspace: Workspace,
    emit: EmitFn,
    *,
    select: _prompt_ui.SelectFn | None,
    is_tty: Callable[[], bool] | None,
) -> None:
    tty_check = is_tty if is_tty is not None else _default_is_tty
    if not tty_check():
        return
    if not policy_agents_md.has_significant_unmanaged_content(workspace):
        return
    select_fn = select if select is not None else _prompt_ui.select
    emit(_INIT_PANEL)
    for _round in range(_MAX_PROMPT_ROUNDS):
        choice = _ask(
            select_fn,
            emit,
            _INIT_QUESTION,
            _INIT_CHOICES,
            _CHOICE_ADOPT,
            fallback_notice=(
                "Prompt unavailable — proceeding with the default: Ralph "
                "Workflow's managed policy block will be added to AGENTS.md."
            ),
        )
        if choice == _CHOICE_EXPLAIN:
            emit(_policy_contents_detail(workspace))
            continue
        if choice == _CHOICE_KEEP:
            policy_agents_md.write_opt_out(workspace)
            emit(
                "Keeping the existing AGENTS.md policy — wrote the opt-out "
                "marker; Ralph Workflow policy enforcement is disabled for "
                "this repository."
            )
        return


def _resolve_chain_agents(load_result: _LoadResult, drain: str) -> list[str]:
    bundle = load_result.policy_bundle
    if bundle is None:
        return []
    try:
        chain = ChainManager(bundle.agents).chain_for_drain(drain)
    except (DrainNotBoundError, ValueError):
        return []
    return [agent.strip() for agent in chain.agents if agent.strip()]


def _build_pipeline_deps_for_remediation(
    load_result: _LoadResult,
    display_context: DisplayContext,
) -> PipelineDeps | None:
    if load_result.policy_bundle is None:
        return None
    try:
        return DefaultPipelineFactory().build(
            load_result.config,
            display_context,
            model_identity=None,
            policy_bundle=load_result.policy_bundle,
            pro_hooks=None,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Could not build pipeline deps for remediation: {}", exc)
        return None


def _make_production_invoke_agent(
    load_result: _LoadResult,
    pipeline_deps: PipelineDeps | None,
    workspace_scope: WorkspaceScope,
    display: ParallelDisplay | None,
    display_context: DisplayContext | None,
) -> InvokePolicyAgent:
    attempt_deps = AttemptRunnerDeps(
        clock=SystemClock(),
        invoke=execute_agent_effect,
        probe_runner=None,
        workspace_probe=None,
        connectivity=None,
    )
    controller = build_entry_point_recovery_controller(
        AgentEntryPoint.PROJECT_POLICY,
        config=load_result.config,
        policy_bundle=load_result.policy_bundle,
        deps=attempt_deps,
        probe_trusted_parent=workspace_scope.root,
    )

    def invoke_agent(
        *,
        phase: str,
        prompt_path: str,
        progress_check: Callable[[], bool] | None = None,
    ) -> bool:
        if pipeline_deps is None or load_result.policy_bundle is None:
            return False

        def build_effect(agent_name: str) -> InvokeAgentEffect:
            return InvokeAgentEffect(
                agent_name=agent_name,
                phase=phase,
                prompt_file=prompt_path,
                drain=phase,
                chain_name=phase,
                requires_completion_evidence=(phase == PHASE_ANALYSIS),
            )

        policy_config = load_result.config.model_copy(
            update={
                "general": load_result.config.general.model_copy(
                    update={"auto_integrate_enabled": False}
                )
            }
        )
        if load_result.run_id:
            _clear_session_completion_sentinel(workspace_scope.root, load_result.run_id)
        chain_agents = _resolve_chain_agents(load_result, phase)

        def attempt_once() -> bool | None:
            with pipeline_capture_kept():
                try:
                    result = run_chain_attempt(
                        AgentEntryPoint.PROJECT_POLICY,
                        phase=phase,
                        agents=chain_agents,
                        controller=controller,
                        build_effect=build_effect,
                        config=policy_config,
                        deps=attempt_deps,
                        progress_check=progress_check,
                        state=PipelineState(phase=phase, rebase=RebaseState()),
                        pipeline_deps=pipeline_deps,
                        workspace_scope=workspace_scope,
                        display=display,
                        display_context=display_context,
                        run_id=load_result.run_id,
                        policy_bundle=load_result.policy_bundle,
                    )
                except (AgentInvocationError, OSError, RuntimeError, ValueError, TypeError) as exc:
                    logger.warning("Policy {} agent could not be launched: {}", phase, exc)
                    raise policy_remediation.RemediationInvocationError(str(exc)) from exc
            if result is None:
                return None
            return result.outcome.kind is AttemptOutcomeKind.COMPLETED

        return attempt_once() is True

    typed: InvokePolicyAgent = invoke_agent
    return typed


def _run_project_policy_attempt(
    *,
    effect: object | None = None,
    invocation: object | None = None,
    config: UnifiedConfig,
    controller: RecoveryController,
    deps: AttemptRunnerDeps,
    state: object | None = None,
    **execute_kwargs: object,
) -> AttemptResult:
    return run_agent_attempt(
        AgentEntryPoint.PROJECT_POLICY,
        effect=effect,
        invocation=invocation,
        config=config,
        controller=controller,
        deps=deps,
        state=state,
        **execute_kwargs,
    )


if AgentEntryPoint.PROJECT_POLICY not in registered_entry_points():
    register_entry_point(
        AgentEntryPoint.PROJECT_POLICY,
        _run_project_policy_attempt,
    )


def _build_workspace(
    load_result: _LoadResult,
    workspace_factory: Callable[[], Workspace] | None,
) -> Workspace:
    if workspace_factory is not None:
        return workspace_factory()
    scope = load_result.workspace_scope
    if scope is None:
        msg = "_build_workspace called with a missing workspace_scope"
        raise RuntimeError(msg)
    return FsWorkspace(scope.root, allowed_roots=scope.allowed_roots)


def _snapshot_working_tree(workspace_scope: WorkspaceScope) -> frozenset[str]:
    try:
        return list_dirty_paths(workspace_scope.root)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.debug("working-tree snapshot failed (non-fatal): {}", exc)
        return frozenset()


RECORD_INTERVAL_SECONDS = 5.0

_commit_policy_changes = policy_finalization.commit_policy_changes
_finalize_ready_state = policy_finalization.finalize_ready_state


def _publish_policy_work(
    commit_policy_updates: PolicyCommit,
    workspace: Workspace,
    workspace_scope: WorkspaceScope,
    user_owned: frozenset[str],
    working_tree_snapshot: WorkingTreeSnapshot,
    emit: Callable[[str], None],
) -> tuple[str, ...]:
    refusals = tuple(commit_policy_updates(workspace_scope, user_owned) or ())
    remediation_writes.forget_committed_writes(workspace, working_tree_snapshot(workspace_scope))
    if refusals:
        emit(refusal_report(refusals))
    wiring = uncommitted_wiring_report(
        workspace_scope, user_owned, remediation_writes.recorded_paths(workspace)
    )
    if wiring:
        emit(wiring)
    return refusals


def _build_emit(
    display_context: DisplayContext,
    emit_factory: Callable[[str], None] | None,
) -> Callable[[str], None]:
    if emit_factory is not None:
        return emit_factory

    def emit(message: str) -> None:
        display = resolve_active_display(None, display_context)
        display.emit_info_panel(
            title="Project-Policy Readiness",
            content=message,
        )

    return emit


def _dispatch_preflight_result(
    *,
    load_result: _LoadResult,
    display_context: DisplayContext,
    display: ParallelDisplay | None,
    result: ReadinessResult,
    workspace_scope: WorkspaceScope,
    workspace: Workspace,
    stack: ProjectStack,
    mode: PolicyMode,
    emit: Callable[[str], None],
    invoke_remediation_agent_factory: Callable[[Workspace], InvokePolicyAgent] | None,
    pre_run_dirty: frozenset[str],
    working_tree_snapshot: WorkingTreeSnapshot,
    commit_policy_updates: PolicyCommit,
    land_policy_round: PolicyRoundLanding | None,
    landing_refusals: Sequence[str] = (),
    on_agents_start: Callable[[], None],
) -> int:
    only_points = result.has_open_points() and not mode.is_explicit()
    waits = only_points and review_waits(workspace, load_result.initial_state, emit)
    chain_agents = _resolve_chain_agents(load_result, PHASE_REMEDIATION)
    if waits or (not chain_agents and invoke_remediation_agent_factory is None):
        if not waits:
            logger.warning(
                "policy_remediation chain has no usable configured agent; "
                "skipping policy and continuing the run."
            )
            emit(
                "project-policy-readiness: the policy_remediation chain has no "
                "configured agent; continuing without a ready policy."
            )
        if not landing_refusals:
            _publish_policy_work(
                commit_policy_updates,
                workspace,
                workspace_scope,
                pre_run_dirty,
                working_tree_snapshot,
                emit,
            )
        return _exit_code_for_not_ready(mode)

    why = why_remediation_starts(result, workspace)
    if why:
        emit(f"project-policy-readiness: policy remediation starts: {why}")
    on_agents_start()
    pipeline_deps = _build_pipeline_deps_for_remediation(load_result, display_context)
    active_display = resolve_active_display(display, display_context)
    if invoke_remediation_agent_factory is not None:
        invoke_agent = invoke_remediation_agent_factory(workspace)
    else:
        invoke_agent = _make_production_invoke_agent(
            load_result,
            pipeline_deps,
            workspace_scope,
            active_display,
            display_context,
        )

    display_scope = nullcontext(active_display) if display is not None else active_display
    resumed_phase = (
        load_result.initial_state.phase if load_result.initial_state is not None else None
    )
    with (
        display_scope,
        remediation_status_bar_session(
            active_display, workspace_scope, resumed_phase=resumed_phase
        ) as started_monotonic,
    ):
        landing = land_policy_round or agent_round_landing(
            load_result=load_result,
            display=active_display,
            display_context=display_context,
            pipeline_deps=pipeline_deps,
        )

        user_owned = pre_run_dirty

        def _record_round() -> None:
            remediation_writes.record_remediation_writes(
                workspace, user_owned, working_tree_snapshot(workspace_scope)
            )

        recorder = RoundRecorder(_record_round, RECORD_INTERVAL_SECONDS)

        def _on_remediation_round_end(attempt: int) -> Sequence[str] | None:
            del attempt
            recorder.close()
            try:
                return landing(workspace_scope, load_result.config, user_owned)
            finally:
                remediation_writes.forget_committed_writes(
                    workspace, working_tree_snapshot(workspace_scope)
                )

        def _on_remediation_attempt(attempt: int) -> None:
            nonlocal user_owned
            user_owned = remediation_writes.with_unrecorded_changes(
                workspace, user_owned, working_tree_snapshot(workspace_scope)
            )
            recorder.open()
            push_remediation_status_bar(
                active_display,
                workspace_scope,
                DEFAULT_MAX_REMEDIATION_ATTEMPTS,
                attempt=attempt,
                run_started_monotonic=started_monotonic,
            )

        def _on_review_attempt(attempt: int) -> None:
            push_review_status_bar(
                active_display,
                workspace_scope,
                attempt if only_points else DEFAULT_ANALYSIS_CAP,
                attempt=attempt,
                run_started_monotonic=started_monotonic,
            )

        push_remediation_status_bar(
            active_display,
            workspace_scope,
            DEFAULT_MAX_REMEDIATION_ATTEMPTS,
            run_started_monotonic=started_monotonic,
        )
        try:
            with pipeline_capture_kept():
                final = run_policy_pipeline(
                    workspace,
                    stack,
                    result.findings,
                    invoke_agent=invoke_agent,
                    entry_phase=mode.entry_phase(),
                    only_points=only_points,
                    reviewable_tree=lambda: committed_tree(Path(workspace_scope.root)),
                    is_tracked=partial(is_tracked_file, Path(workspace_scope.root)),
                    analysis_cap=DEFAULT_ANALYSIS_CAP,
                    emit=emit,
                    on_remediation_attempt=_on_remediation_attempt,
                    on_review_attempt=_on_review_attempt,
                    on_remediation_round_end=_on_remediation_round_end,
                    landing_refusals=landing_refusals,
                    probe_capture=partial(probe_rejected_capture, announce=emit),
                )
        finally:
            recorder.close()
    user_owned = remediation_writes.with_unrecorded_changes(
        workspace, user_owned, working_tree_snapshot(workspace_scope)
    )
    refusals = _publish_policy_work(
        commit_policy_updates, workspace, workspace_scope, user_owned, working_tree_snapshot, emit
    )
    emit_missing_project_check(workspace, emit)
    if final.is_ready() and not refusals:
        _emit_and_push_readiness_assessment(
            emit,
            display,
            workspace_scope,
            final.assessment,
            push_status=(resumed_phase is None),
        )
        _finalize_ready_state(
            workspace,
            workspace_scope,
            stack,
            user_owned,
            commit_policy_updates=commit_policy_updates,
            assessment=final.assessment,
            command_outcomes=final.command_outcomes,
        )
        remediation_writes.forget_committed_writes(
            workspace,
            working_tree_snapshot(workspace_scope),
            engine_wrote={policy_markers.AGENTS_MD} - user_owned,
        )
        return _EXIT_SUCCESS
    _emit_and_push_readiness_assessment(
        emit,
        display,
        workspace_scope,
        final.assessment,
        push_status=(resumed_phase is None),
    )
    emit("\n".join(final.report_lines))
    return _exit_code_for_not_ready(mode)


def _exit_code_for_not_ready(mode: PolicyMode) -> int:
    if mode.exits_after():
        return _EXIT_PREFLIGHT
    return _EXIT_SUCCESS


def run_project_policy_readiness(
    *,
    load_result: _LoadResult,
    display_context: DisplayContext,
    display: ParallelDisplay | None = None,
    mode: PolicyMode = PolicyMode.NORMAL,
    workspace_factory: Callable[[], Workspace] | None = None,
    emit_factory: Callable[[str], None] | None = None,
    invoke_remediation_agent_factory: Callable[[Workspace], InvokePolicyAgent] | None = None,
    select_factory: _prompt_ui.SelectFn | None = None,
    is_tty: Callable[[], bool] | None = None,
    working_tree_snapshot: WorkingTreeSnapshot = _snapshot_working_tree,
    commit_policy_updates: PolicyCommit = _commit_policy_changes,
    catchup_factory: CatchupFactory | None = None,
    recover_integration: IntegrationRecovery | None = None,
    land_policy_round: PolicyRoundLanding | None = None,
    land_readiness_commits: ReadinessLanding | None = None,
    on_agents_start: Callable[[], None] = lambda: None,
) -> int:
    if load_result.workspace_scope is not None:
        _recover_pending_integration(
            load_result.workspace_scope, load_result.config, recover_integration, on_agents_start
        )
    with catchup_during_readiness(load_result.config, load_result.workspace_scope, catchup_factory):
        exit_code = _guarded_policy_readiness(
            load_result=load_result,
            display_context=display_context,
            display=display,
            mode=mode,
            workspace_factory=workspace_factory,
            emit_factory=emit_factory,
            invoke_remediation_agent_factory=invoke_remediation_agent_factory,
            select_factory=select_factory,
            is_tty=is_tty,
            working_tree_snapshot=working_tree_snapshot,
            commit_policy_updates=commit_policy_updates,
            land_policy_round=land_policy_round,
            on_agents_start=on_agents_start,
        )
    if load_result.workspace_scope is not None:
        (land_readiness_commits or default_land_readiness_commits)(
            load_result.workspace_scope, load_result.config
        )
    return exit_code


IntegrationRecovery = Callable[["WorkspaceScope", "UnifiedConfig"], object]


def _recover_pending_integration(
    scope: WorkspaceScope,
    config: UnifiedConfig,
    recover: IntegrationRecovery | None,
    on_agents_start: Callable[[], None],
) -> None:
    try:
        if recover is None:
            recover_interrupted_integration(scope, config, on_agents_start)
        else:
            recover(scope, config)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        logger.warning("integration recovery before policy readiness failed: {}", exc)


def _working_tree_diff(root: Path) -> str:
    result = run_process(
        "git",
        ("diff", "-U0", "--no-color", "--no-ext-diff", "HEAD"),
        options=ProcessRunOptions(cwd=root),
    )
    return result.stdout if result.returncode == 0 else ""


def _guarded_policy_readiness(
    *,
    load_result: _LoadResult,
    display_context: DisplayContext,
    display: ParallelDisplay | None,
    mode: PolicyMode,
    workspace_factory: Callable[[], Workspace] | None,
    emit_factory: Callable[[str], None] | None,
    invoke_remediation_agent_factory: Callable[[Workspace], InvokePolicyAgent] | None,
    select_factory: _prompt_ui.SelectFn | None,
    is_tty: Callable[[], bool] | None,
    working_tree_snapshot: WorkingTreeSnapshot,
    commit_policy_updates: PolicyCommit,
    land_policy_round: PolicyRoundLanding | None,
    on_agents_start: Callable[[], None],
) -> int:
    scope = load_result.workspace_scope
    if scope is not None:
        root = Path(scope.root)
        policy_validators.set_working_tree_diff_provider(lambda: _working_tree_diff(root))
    try:
        return _run_policy_readiness(
            load_result=load_result,
            display_context=display_context,
            display=display,
            mode=mode,
            workspace_factory=workspace_factory,
            emit_factory=emit_factory,
            invoke_remediation_agent_factory=invoke_remediation_agent_factory,
            select_factory=select_factory,
            is_tty=is_tty,
            working_tree_snapshot=working_tree_snapshot,
            commit_policy_updates=commit_policy_updates,
            land_policy_round=land_policy_round,
            on_agents_start=on_agents_start,
        )
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError) as exc:
        logger.opt(exception=True).warning(
            "project-policy preflight crashed ({}); continuing to the "
            "development run without a ready policy.",
            exc,
        )
        _emit_safely(
            display_context,
            emit_factory,
            "project-policy-readiness: the policy preflight failed unexpectedly "
            f"({type(exc).__name__}: {exc}). Continuing to the development run.",
        )
        return _exit_code_for_not_ready(mode)
    finally:
        policy_validators.set_working_tree_diff_provider(None)


def _emit_and_push_readiness_assessment(
    emit: Callable[[str], None],
    display: ParallelDisplay | None,
    workspace_scope: WorkspaceScope,
    assessment: policy_models.ReadinessAssessment | None,
    *,
    push_status: bool = True,
) -> None:
    if assessment is not None:
        dims = ", ".join(
            f"{name}={'true' if value else 'false'}" for name, value in assessment.as_dict().items()
        )
        emit(f"readiness-assessment: {dims}")
        if assessment.structure_complete and not (
            assessment.implementation_verified and assessment.outcome_evidence_reviewed
        ):
            false_dims: list[str] = []
            if not assessment.implementation_verified:
                false_dims.append("implementation verified")
            if not assessment.outcome_evidence_reviewed:
                false_dims.append("outcome evidence reviewed")
            verb = "is" if len(false_dims) == 1 else "are"
            dims_str = " and ".join(false_dims)
            emit(
                "readiness-assessment-note: structural READY is the "
                "caching gate; structural READY is NOT semantic "
                f"correctness ({dims_str} {verb} still false)"
            )
    if display is not None and push_status:
        run_started_monotonic: float | None = None
        active_display_obj: object = display
        if active_display_obj is not None:
            anchor: object = getattr(active_display_obj, "run_started_monotonic", None)
            if isinstance(anchor, float):
                run_started_monotonic = anchor
        try:
            push_readiness_assessment_status_bar(
                display,
                workspace_scope,
                assessment,
                run_started_monotonic=run_started_monotonic,
            )
        except (OSError, RuntimeError, ValueError, AttributeError) as exc:
            logger.debug(
                "readiness-assessment status-bar push failed (non-fatal): {}",
                exc,
            )


def _emit_safely(
    display_context: DisplayContext,
    emit_factory: Callable[[str], None] | None,
    message: str,
) -> None:
    try:
        _build_emit(display_context, emit_factory)(message)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.debug("policy failure could not be displayed: {}", exc)


def _run_policy_readiness(
    *,
    load_result: _LoadResult,
    display_context: DisplayContext,
    display: ParallelDisplay | None,
    mode: PolicyMode,
    workspace_factory: Callable[[], Workspace] | None,
    emit_factory: Callable[[str], None] | None,
    invoke_remediation_agent_factory: Callable[[Workspace], InvokePolicyAgent] | None,
    select_factory: _prompt_ui.SelectFn | None,
    is_tty: Callable[[], bool] | None,
    working_tree_snapshot: WorkingTreeSnapshot,
    commit_policy_updates: PolicyCommit,
    land_policy_round: PolicyRoundLanding | None,
    on_agents_start: Callable[[], None],
) -> int:
    workspace_scope = load_result.workspace_scope
    if workspace_scope is None:
        return _EXIT_SUCCESS

    emit = _build_emit(display_context, emit_factory)
    workspace = _build_workspace(load_result, workspace_factory)
    if not mode.resets_policy() and not policy_agents_md.is_opted_out(workspace):
        tried = probe_rejected_capture(workspace, emit)
        if tried:
            emit(f"project-policy-readiness: {tried}")
    pre_run_dirty = remediation_writes.without_ralph_authored(
        workspace, working_tree_snapshot(workspace_scope)
    )

    reset_paths: list[str] = []
    if mode.resets_policy():
        reset_paths = reset_policy_state(workspace)
        emit(
            f"project-policy-readiness: reset {len(reset_paths)} policy path(s); "
            "regenerating from scratch"
        )

    if not mode.is_explicit():
        _maybe_offer_inline_policy_skip(workspace, emit, select=select_factory, is_tty=is_tty)
        if not policy_schema_upgrade._maybe_resolve_schema_upgrade(
            workspace, emit, select=select_factory, is_tty=is_tty
        ):
            return _EXIT_SUCCESS

    stack = get_project_stack(workspace)
    is_tracked = partial(is_tracked_file, Path(workspace_scope.root))
    result = run_policy_readiness_preflight(workspace, stack, emit=emit, is_tracked=is_tracked)
    if not mode.is_explicit():
        result = defer_verify_command_repair(result, load_result.initial_state, emit)

    if result.is_skipped() and not mode.is_explicit():
        emit("project-policy-readiness: skipped (opt-out marker present)")
        return _EXIT_SUCCESS

    dirty = working_tree_snapshot(workspace_scope)
    pre_run_dirty = remediation_writes.with_unrecorded_changes(
        workspace,
        pre_run_dirty,
        dirty,
        engine_wrote={
            *remediation_writes.policy_scope_paths(workspace),
            *reset_paths,
            *result.changed_files,
        },
    )
    remediation_writes.record_remediation_writes(workspace, pre_run_dirty, dirty)
    root = Path(workspace_scope.root)
    waiting = gaps_that_wait(result, load_result.initial_state, root, stack, pre_run_dirty)
    if waiting and not mode.is_explicit():
        emit(waiting)
        return _EXIT_SUCCESS
    refusals: tuple[str, ...] = ()
    if result.is_ready() and not mode.is_explicit():
        refusals = _publish_policy_work(
            commit_policy_updates,
            workspace,
            workspace_scope,
            pre_run_dirty,
            working_tree_snapshot,
            emit,
        )
    if result.is_ready() and not mode.is_explicit() and not refusals:
        emit(readiness_line(result))
        emit_missing_project_check(workspace, emit)
        _emit_and_push_readiness_assessment(
            emit,
            display,
            workspace_scope,
            result.assessment,
        )
        _finalize_ready_state(
            workspace,
            workspace_scope,
            stack,
            pre_run_dirty,
            commit_policy_updates=commit_policy_updates,
        )
        remediation_writes.forget_committed_writes(
            workspace,
            working_tree_snapshot(workspace_scope),
            engine_wrote={policy_markers.AGENTS_MD} - pre_run_dirty,
        )
        return _EXIT_SUCCESS

    return _dispatch_preflight_result(
        load_result=load_result,
        display_context=display_context,
        display=display,
        result=result,
        workspace_scope=workspace_scope,
        workspace=workspace,
        stack=stack,
        mode=mode,
        emit=emit,
        invoke_remediation_agent_factory=invoke_remediation_agent_factory,
        pre_run_dirty=pre_run_dirty,
        working_tree_snapshot=working_tree_snapshot,
        commit_policy_updates=commit_policy_updates,
        land_policy_round=land_policy_round,
        landing_refusals=refusals,
        on_agents_start=on_agents_start,
    )


make_production_invoke_agent = _make_production_invoke_agent

__all__ = [
    "_EXIT_PREFLIGHT",
    "_EXIT_SUCCESS",
    "EmitFn",
    "LoadResult",
    "PolicyMode",
    "make_production_invoke_agent",
    "run_project_policy_readiness",
]
