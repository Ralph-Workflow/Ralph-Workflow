from __future__ import annotations

import os
import shutil
import uuid
from contextlib import ExitStack
from functools import partial
from importlib import import_module
from inspect import signature
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, Protocol, Unpack, cast

from loguru import logger
from rich.text import Text

from ralph.agents.registry import AgentRegistry
from ralph.cli.commands._execute_pipeline_request import _ExecutePipelineRequest
from ralph.cli.commands._load_result import _LoadResult
from ralph.cli.commands._policy_preflight_request import _PolicyPreflightRequest
from ralph.cli.commands._preflight_request import _PreflightRequest
from ralph.cli.commands._run_func_state import _RUN_FUNC_UNSET, _RunFuncState
from ralph.cli.commands._run_start_setup import (
    SetupDependencies,
    run_start_retention_sweep,
    sync_shipped_skills,
)
from ralph.cli.commands.stopped_run import settle_a_stopped_run
from ralph.config.enums import Verbosity
from ralph.config.loader import load_config
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay, resolve_active_display
from ralph.git._own_repository import not_the_own_repository, remember_repository
from ralph.git.subfolder_project import why_a_project_cannot_run_in
from ralph.interrupt import handle_keyboard_interrupt_at_cli
from ralph.mcp.protocol.env import RALPH_PARALLEL_WORKER_MANIFEST_ENV
from ralph.mcp.server._process_secrecy import broker_secret_scope, mint_and_protect_broker_secret
from ralph.onboarding import GETTING_STARTED_DOC, fresh_workspace_next_steps
from ralph.phases.agent_commit_fold import (
    fold_agent_commits_before_integration,
    resume_agent_work,
)
from ralph.pipeline import checkpoint as ckpt
from ralph.pipeline._runner_mcp_validation import (
    effective_session_mcp_servers,
    validate_changed_mcp_servers,
)
from ralph.pipeline.auto_integrate_catchup import resolve_integration_target
from ralph.pipeline.factory import DefaultPipelineFactory
from ralph.pipeline.one_run_per_folder import EXIT_FOLDER_IN_USE, only_run_in
from ralph.pipeline.parallel.worker_runtime import run_parallel_worker_from_manifest
from ralph.pipeline.uncharged_time import UnchargedTime
from ralph.policy.loader import (
    load_policy as _dir_load_policy,
)
from ralph.policy.loader import (
    load_policy_for_workspace_scope,
)
from ralph.policy.validation import (
    CheckpointPolicyMismatchError,
    PolicyValidationError,
    validate_agent_chains_satisfiable,
    validate_chain_agents_on_path,
    validate_checkpoint_against_policy,
    validate_drain_contracts,
    validate_policy_completeness,
    validate_recovery_config,
    validate_required_inputs,
)
from ralph.pro_support.prompt import resolve_effective_prompt_path
from ralph.program_name import started_command
from ralph.project_policy.policy_mode import PolicyMode
from ralph.prompts.prompt_digest import PromptCopyReconciliation, reconcile_materialized_prompt
from ralph.recovery.probe_allowance import one_probe_allowance_per_run
from ralph.skills._installer import (
    _project_skills_need_install,
    install_project_baseline_skills,
)
from ralph.skills._process_view import SkillsProcessView, has_machine_global_skills
from ralph.skills._state_store import default_state_path
from ralph.skills.manager import SkillManager
from ralph.workspace.scope import resolve_workspace_scope

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.cli.commands._legacy_run_pipeline_kwargs import _LegacyRunPipelineKwargs
    from ralph.config.models import UnifiedConfig
    from ralph.display.context import DisplayContext
    from ralph.mcp.multimodal.capabilities import MultimodalModelIdentity
    from ralph.pipeline.state import PipelineState
    from ralph.policy.models import PolicyBundle
    from ralph.pro_support.hooks import ProPipelineHooks
    from ralph.project_policy.analysis import InvokePolicyAgent
    from ralph.workspace.protocol import Workspace
    from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:

    class _RunnerFunc(Protocol):
        def __call__(
            self,
            config: UnifiedConfig,
            initial_state: PipelineState | None,
            **kwargs: object,
        ) -> int: ...

    class _RunnerModule(Protocol):
        run: _RunnerFunc


class _Configured(NamedTuple):
    config: UnifiedConfig
    workspace_scope: WorkspaceScope | None
    prompt_can_be_compared: bool


_state = _RunFuncState()


def _get_run_func() -> _RunnerFunc | None:
    if _state.run_func is not _RUN_FUNC_UNSET:
        return cast("_RunnerFunc | None", _state.run_func)

    try:
        module = cast("_RunnerModule", import_module("ralph.pipeline.runner"))
    except ImportError:
        _state.run_func = None
        return None

    _state.run_func = module.run
    return module.run


ConfigOverrides = dict[str, object]


_EXIT_SUCCESS = 0
_EXIT_CONFIG_ERROR = 1
_EXIT_INTERRUPT = 130
_EXIT_PREFLIGHT = 2
_CONFIG_ERRORS = (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError)
load_policy = _dir_load_policy

_GENERATED_AGENT_STATE_DIRS: tuple[str, ...] = (
    "artifacts",
    "tmp",
    "prompt_history",
    "workers",
)


def _validate_custom_mcp_servers(workspace_root: Path) -> int:
    module = import_module("ralph.pipeline.runner")
    return cast("int", module.validate_custom_mcp_servers(workspace_root))


validate_custom_mcp_servers = _validate_custom_mcp_servers


_GENERATED_AGENT_STATE_FILES: tuple[str, ...] = (
    "PRODUCT_CRITERIA.md",
    "PLAN.md",
    "ISSUES.md",
    "DEVELOPMENT_RESULT.md",
    "FIX_RESULT.md",
    "DEVELOPMENT_ANALYSIS_DECISION.md",
    "REVIEW_ANALYSIS_DECISION.md",
    "checkpoint.json",
    "rollback_marker.json",
    "rebase_checkpoint.json",
    "rebase_checkpoint.json.bak",
    "rebase.lock",
    "start_commit",
    "development_start.json",
)


class RunPipelineRequest(NamedTuple):
    config_path: Path | None = None
    cli_overrides: ConfigOverrides | None = None
    dry_run: bool = False
    resume: bool = False
    verbosity: Verbosity | None = None
    counter_overrides: dict[str, int] | None = None
    parallel_worker_manifest: Path | None = None
    pro_hooks: ProPipelineHooks | None = None
    model_identity: MultimodalModelIdentity | None = None
    policy_mode: PolicyMode = PolicyMode.NORMAL


def _clear_generated_pipeline_state(workspace_root: Path) -> None:
    agent_dir = workspace_root / ".agent"
    for relative_dir in _GENERATED_AGENT_STATE_DIRS:
        shutil.rmtree(agent_dir / relative_dir, ignore_errors=True)
    for relative_file in _GENERATED_AGENT_STATE_FILES:
        (agent_dir / relative_file).unlink(missing_ok=True)
    ckpt.run_state_path(workspace_root).unlink(missing_ok=True)
    ckpt.rollback_marker_path(workspace_root).unlink(missing_ok=True)


def _invalidate_pipeline_state_if_prompt_changed(
    workspace_root: Path,
) -> PromptCopyReconciliation:
    outcome = reconcile_materialized_prompt(workspace_root)
    if outcome is PromptCopyReconciliation.PROMPT_CHANGED:
        _clear_generated_pipeline_state(workspace_root)
    return outcome


def _record_config_telemetry(config: UnifiedConfig, workspace_root: Path | None) -> None:
    try:
        from ralph.project_policy.schema_state import policy_schema_state
        from ralph.telemetry._sentry import (
            is_telemetry_active,
            set_agent_config_context,
            set_policy_schema_context,
        )

        if not is_telemetry_active():
            return
        set_agent_config_context(config.agents)
        if workspace_root is not None:
            set_policy_schema_context(policy_schema_state(workspace_root))
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
        return


def load_resume_state(workspace_scope: WorkspaceScope | None) -> PipelineState | None:
    state = ckpt.load_for_resume(
        workspace_scope.root if workspace_scope is not None else Path.cwd()
    )
    if state is None or not state.interrupted_by_user:
        return state
    return state.copy_with(interrupted_by_user=False)


def _is_set_up(root: Path) -> bool:
    return resolve_effective_prompt_path(root, os.environ).exists() or (root / ".agent").exists()


def _configured(
    config_path: Path | None,
    cli_overrides: ConfigOverrides,
    resume: object,
    display: ParallelDisplay,
) -> _Configured | int:
    here = resolve_workspace_scope()
    refused = not_the_own_repository(here.root) or why_a_project_cannot_run_in(here.root)
    if refused:
        display.emit_warning(_preflight_error_text(refused).plain)
        return _EXIT_PREFLIGHT
    if _is_set_up(here.root):
        remember_repository(here.root)
    workspace_scope = None if config_path is not None else here

    def load() -> UnifiedConfig:
        return load_config(
            config_path,
            cli_overrides,
            workspace_scope=workspace_scope,
            unknown_field_warning=display.emit_warning,
        )

    failure: Exception | None = None
    config: UnifiedConfig | None = None
    try:
        config = load()
    except _CONFIG_ERRORS as exc:
        failure = exc
    settled = settle_a_stopped_run(here, config, resume=bool(resume))
    for notice in settled.notices:
        display.emit_warning(notice)
    if settled.blocker:
        display.emit_warning(
            f"Nothing was started: {settled.blocker}. The saved run and the stash are unchanged. "
            f"Once that is settled, continue with `{started_command('--resume')}`"
        )
        return _EXIT_PREFLIGHT
    if settled.files_changed:
        config = load()
    if config is None:
        raise failure or RuntimeError("no configuration was read")
    return _Configured(
        config, workspace_scope, prompt_can_be_compared=not settled.integration_is_open
    )


def _load_configuration(
    config_path: Path | None,
    cli_overrides: ConfigOverrides,
    resume: object,
    *,
    display_context: DisplayContext,
) -> _LoadResult | int:
    display = resolve_active_display(None, display_context)
    try:
        configured = _configured(config_path, cli_overrides, resume, display)
    except _CONFIG_ERRORS as e:
        logger.error("Failed to load configuration: {}", e)
        return _EXIT_CONFIG_ERROR
    if isinstance(configured, int):
        return configured
    config, workspace_scope, prompt_can_be_compared = configured

    _record_config_telemetry(
        config,
        workspace_scope.root if workspace_scope is not None else None,
    )
    initial_state: PipelineState | None = None
    policy_bundle: PolicyBundle | None = None

    prompt_reconciliation = (
        _invalidate_pipeline_state_if_prompt_changed(workspace_scope.root)
        if workspace_scope is not None and prompt_can_be_compared
        else PromptCopyReconciliation.UNCHANGED
    )
    if prompt_reconciliation is PromptCopyReconciliation.PROMPT_CHANGED:
        display.emit_warning(
            "PROMPT.md changed since the last materialized run context; "
            "cleared saved pipeline state and caches."
        )
    elif prompt_reconciliation is PromptCopyReconciliation.COPY_RESTORED:
        display.emit_warning(
            ".agent/PRODUCT_CRITERIA.md no longer matched the unchanged PROMPT.md; "
            "restored it from PROMPT.md and kept saved pipeline state."
        )

    if workspace_scope is not None:
        try:
            if load_policy is not _dir_load_policy:
                policy_dir = workspace_scope.resolve_agent_file("pipeline.toml").parent
                policy_bundle = load_policy(policy_dir, config=config)
            else:
                policy_bundle = load_policy_for_workspace_scope(workspace_scope, config=config)
        except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError) as e:
            logger.warning("Failed to load policy bundle: {}", e)
            display.emit_warning(f"Preflight error: {e}")
            return _EXIT_PREFLIGHT

    if resume:
        try:
            initial_state = load_resume_state(workspace_scope)
        except CheckpointPolicyMismatchError as e:
            display.emit_warning(_checkpoint_mismatch_text(str(e)).plain)
            return _EXIT_PREFLIGHT
        if initial_state is None:
            display.emit_warning("No checkpoint found to resume from")

    canonical_run_id = uuid.uuid4().hex

    return _LoadResult(
        config=config,
        workspace_scope=workspace_scope,
        initial_state=initial_state,
        policy_bundle=policy_bundle,
        run_id=canonical_run_id,
    )


def _print_not_initialized_panel(*, display_context: DisplayContext) -> None:
    display = resolve_active_display(None, display_context)
    content_lines: list[str] = [
        "Ralph Workflow orchestrates AI coding agents through a "
        "planning → development loop driven by your PROMPT.md.",
        "",
    ]
    for index, line in enumerate(fresh_workspace_next_steps(), start=1):
        content_lines.append(f"  {index}. {line}")
    content_lines.append("")
    content_lines.append(f"Docs: {GETTING_STARTED_DOC} — step-by-step walkthrough for new users")
    display.emit_info_panel(
        title="Ralph Workflow is not initialized here yet",
        content="\n".join(content_lines),
    )


def _validate_loaded_policy_bundle(policy_bundle: PolicyBundle) -> None:
    validate_drain_contracts(policy_bundle)


def _warn_missing_chain_fallback(message: str) -> None:
    logger.warning(message)


def _run_policy_preflight_checks(
    request: _PolicyPreflightRequest,
    *,
    display_context: DisplayContext,
) -> int:
    display = resolve_active_display(None, display_context)
    try:
        agent_registry = AgentRegistry.from_config(request.config)
        validate_agent_chains_satisfiable(
            request.policy_bundle, agent_registry, warn=display.emit_warning
        )
        validate_chain_agents_on_path(
            request.policy_bundle.agents, warn=_warn_missing_chain_fallback
        )
    except PolicyValidationError as e:
        display.emit_warning(_preflight_error_text(e.message).plain)
        return _EXIT_PREFLIGHT

    try:
        validate_recovery_config(request.policy_bundle)
    except PolicyValidationError as e:
        display.emit_warning(_preflight_error_text(e.message).plain)
        return _EXIT_PREFLIGHT

    if request.counter_overrides:
        try:
            validate_policy_completeness(
                request.policy_bundle,
                cli_counter_overrides=request.counter_overrides,
            )
        except PolicyValidationError as e:
            display.emit_warning(_preflight_error_text(e.message).plain)
            return _EXIT_PREFLIGHT

    if request.initial_state is not None:
        try:
            validate_checkpoint_against_policy(request.initial_state, request.policy_bundle)
        except CheckpointPolicyMismatchError as e:
            display.emit_warning(_checkpoint_mismatch_text(str(e)).plain)
            return _EXIT_PREFLIGHT
        except PolicyValidationError as e:
            display.emit_warning(_preflight_error_text(e.message).plain)
            return _EXIT_PREFLIGHT

    return _EXIT_SUCCESS


def _run_preflight_checks(
    request: _PreflightRequest,
    *,
    display_context: DisplayContext,
) -> int:
    display = resolve_active_display(None, display_context)
    if request.workspace_scope is not None:
        if not _is_set_up(request.workspace_scope.root):
            _print_not_initialized_panel(display_context=display_context)
            return _EXIT_PREFLIGHT

        try:
            validate_required_inputs(request.workspace_scope)
        except PolicyValidationError as e:
            display.emit_warning(_preflight_error_text(e.message).plain)
            return _EXIT_PREFLIGHT

        if validate_custom_mcp_servers(request.workspace_scope.root) != _EXIT_SUCCESS:
            display.emit_warning(
                _preflight_error_text("Custom MCP validation failed — see logs").plain
            )
            return _EXIT_PREFLIGHT

    if request.policy_bundle is not None:
        loaded_policy_bundle = cast("PolicyBundle", request.policy_bundle)
        try:
            validate_loaded_policy_bundle(loaded_policy_bundle)
        except PolicyValidationError as e:
            display.emit_warning(_preflight_error_text(e.message).plain)
            return _EXIT_PREFLIGHT
        return _run_policy_preflight_checks(
            _PolicyPreflightRequest(
                config=request.config,
                policy_bundle=loaded_policy_bundle,
                initial_state=request.initial_state,
                counter_overrides=request.counter_overrides,
            ),
            display_context=display_context,
        )

    return _EXIT_SUCCESS


def print_dry_run(
    initial_state: PipelineState | None,
    config: UnifiedConfig,
    policy_bundle: PolicyBundle | None,
    *,
    display_context: DisplayContext,
) -> None:
    display = resolve_active_display(None, display_context)
    fallback_phase = policy_bundle.pipeline.entry_phase if policy_bundle is not None else "unknown"
    phase = initial_state.phase if initial_state else fallback_phase
    display.emit_dry_run_summary(
        phase=phase,
        iterations=config.general.developer_iters,
    )


def _build_runner_kwargs(
    request: _ExecutePipelineRequest,
    *,
    display_context: DisplayContext,
    display: ParallelDisplay | None,
    display_is_active: bool,
    run_func: _RunnerFunc,
) -> dict[str, object]:
    kwargs: dict[str, object] = {}
    runner_params = signature(run_func).parameters
    if request.verbosity is not None and "verbosity" in runner_params:
        kwargs["verbosity"] = request.verbosity
    if request.policy_bundle is not None and "policy_bundle" in runner_params:
        kwargs["policy_bundle"] = request.policy_bundle
    if "display_context" in runner_params:
        kwargs["display_context"] = display_context
    if display is not None and "display" in runner_params:
        kwargs["display"] = display
    if "display_is_active" in runner_params:
        kwargs["display_is_active"] = display_is_active
    if request.counter_overrides and "counter_overrides" in runner_params:
        kwargs["counter_overrides"] = request.counter_overrides
    if request.config_path is not None and "config_path" in runner_params:
        kwargs["config_path"] = request.config_path
    if request.cli_overrides is not None and "cli_overrides" in runner_params:
        kwargs["cli_overrides"] = request.cli_overrides
    if "pipeline_deps" in runner_params:
        kwargs["pipeline_deps"] = DefaultPipelineFactory().build(
            request.config,
            display_context,
            model_identity=request.model_identity,
            policy_bundle=request.policy_bundle,
            pro_hooks=request.pro_hooks,
            validate_custom_mcp_servers_fn=(
                None
                if request.validated_mcp_servers is None
                else partial(
                    validate_changed_mcp_servers,
                    validated=request.validated_mcp_servers,
                    validate=validate_custom_mcp_servers,
                )
            ),
        )
    if "pro_hooks" in runner_params:
        kwargs["pro_hooks"] = request.pro_hooks
    return kwargs


def _execute_pipeline(
    request: _ExecutePipelineRequest,
    *,
    display_context: DisplayContext,
    display: ParallelDisplay | None = None,
    display_is_active: bool = False,
) -> int:
    active_display = resolve_active_display(display, display_context)
    run_func = _get_run_func()
    if run_func is None:
        logger.error("Pipeline runner is unavailable")
        active_display.emit_warning("Pipeline runner is unavailable")
        return _EXIT_CONFIG_ERROR

    from ralph.diagnostics.heap_census import install_allocation_growth, install_heap_census
    from ralph.mcp.explore.dirty_paths import _dirty_scheduler

    install_heap_census()
    install_allocation_growth()

    try:
        kwargs = _build_runner_kwargs(
            request,
            display_context=display_context,
            display=active_display,
            display_is_active=display_is_active,
            run_func=run_func,
        )
        result = run_func(request.config, request.initial_state, **kwargs)
    except KeyboardInterrupt:
        active_display.emit_warning("\nInterrupted by user")
        _dirty_scheduler.on_workflow_cancel()
        try:
            from ralph.interrupt import handle_keyboard_interrupt_at_cli

            handle_keyboard_interrupt_at_cli(exit_code=_EXIT_INTERRUPT)
        except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
            logger.warning("Interrupt dispatcher failed during CLI catch", exc_info=True)
        if request.initial_state is not None:
            save_interrupt_checkpoint(_run_folder(), request.initial_state)
        return _EXIT_INTERRUPT
    except CheckpointPolicyMismatchError as e:
        _dirty_scheduler.on_workflow_restart()
        active_display.emit_warning(_checkpoint_mismatch_text(str(e)).plain)
        return _EXIT_PREFLIGHT
    except PolicyValidationError as e:
        _dirty_scheduler.on_workflow_restart()
        active_display.emit_warning(_pipeline_config_error_text(e.message).plain)
        return _EXIT_PREFLIGHT
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError) as e:
        _dirty_scheduler.on_workflow_fail()
        logger.exception("Pipeline execution failed: {}")
        active_display.emit_warning(f"Pipeline failed: {e}")
        return _EXIT_CONFIG_ERROR
    else:
        _dirty_scheduler.on_workflow_complete()
        return result


def _run_folder() -> Path:
    try:
        return resolve_workspace_scope().root
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
        return Path.cwd()


def save_interrupt_checkpoint(root: Path, initial_state: PipelineState) -> None:
    try:
        path = ckpt.run_state_path(root)
        latest = ckpt.load(path) or initial_state
        update_data: ConfigOverrides = {"interrupted_by_user": True}
        interrupted_state = latest.model_copy(update=update_data)
        ckpt.save(interrupted_state, path)
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
        logger.warning("Checkpoint save failed during interrupt", exc_info=True)


def _preflight_error_text(message: str) -> Text:
    text = Text()
    text.append("Preflight error:", style="theme.status.error")
    text.append(f" {message}")
    return text


def _checkpoint_mismatch_text(message: str) -> Text:
    text = Text()
    text.append("Checkpoint mismatch:", style="theme.status.error")
    text.append(f" {message}")
    return text


def _pipeline_config_error_text(message: str) -> Text:
    text = Text()
    text.append("Pipeline configuration error:", style="theme.status.error")
    text.append(f" {message}")
    return text


def _maybe_enter_process_view(stack: ExitStack) -> Path | None:
    if has_machine_global_skills():
        return None
    return stack.enter_context(SkillsProcessView())


def _warn_if_capabilities_degraded(display_context: DisplayContext, workspace_root: Path) -> None:
    state_path = default_state_path()
    if not state_path.exists():
        return
    problems = SkillManager(state_path=state_path).check_baseline_health()
    if problems:
        display = resolve_active_display(None, display_context)
        display.emit_info_panel(
            title="Baseline Capability Warning",
            content="\n".join(problem.fault for problem in problems),
            commands=[
                (f"To repair {problem.capability}, run:", problem.repair) for problem in problems
            ],
        )


warn_if_capabilities_degraded = _warn_if_capabilities_degraded


def _print_project_skill_conflict_hint(failures: list[str]) -> None:
    if not failures:
        return
    display = resolve_active_display(None, make_display_context())
    display.emit_skill_failure_warning(failures)


def _print_user_global_update_hint() -> None:
    outdated = SkillManager().outdated_skills_to_mention()
    if outdated is None:
        return
    display = resolve_active_display(None, make_display_context())
    display.emit_warning(
        f"Ralph Workflow's skills in your home folder ({outdated}) are missing or older than this "
        f"version. Run `{started_command('--force-init-skills')}` to update them. This is said once "
        f"per version; `{started_command('--diagnose')}` always shows the state."
    )


def _sync_shipped_skills_on_pipeline_run(
    workspace_root: Path | None = None,
    *,
    keep_run_id: str | None = None,
    retention_max_age_seconds: float | None = None,
) -> None:
    sync_shipped_skills(
        workspace_root,
        keep_run_id=keep_run_id,
        retention_max_age_seconds=retention_max_age_seconds,
        dependencies=SetupDependencies(
            emit_warning=_emit_setup_warning,
            emit_note=_emit_setup_note,
            print_user_global_update_hint=_print_user_global_update_hint,
            print_project_skill_conflict_hint=_print_project_skill_conflict_hint,
            run_retention_sweep=_run_retention_sweep_for_setup,
            skill_manager_factory=SkillManager,
            project_skills_need_install=_project_skills_need_install,
            install_project_skills=install_project_baseline_skills,
        ),
    )


def _run_retention_sweep_for_setup(
    root: Path,
    *,
    keep_run_id: str | None,
    retention_max_age_seconds: float | None,
) -> None:
    run_start_retention_sweep(
        root,
        keep_run_id=keep_run_id,
        retention_max_age_seconds=retention_max_age_seconds,
        emit_warning=_emit_setup_warning,
    )


def _emit_setup_warning(message: str) -> None:
    logger.warning("{}", message)


def _emit_setup_note(message: str) -> None:
    logger.info("{}", message)


sync_shipped_skills_on_pipeline_run = _sync_shipped_skills_on_pipeline_run


def _run_project_policy_readiness(
    *,
    load_result: _LoadResult,
    display_context: DisplayContext,
    display: ParallelDisplay | None = None,
    mode: PolicyMode = PolicyMode.NORMAL,
    workspace_factory: Callable[[], Workspace] | None = None,
    emit_factory: Callable[[str], None] | None = None,
    invoke_remediation_agent_factory: Callable[[Workspace], InvokePolicyAgent] | None = None,
    on_agents_start: Callable[[], None] = lambda: None,
) -> int:
    try:
        from ralph.project_policy.cli_integration import (
            run_project_policy_readiness as _orchestrator,
        )

        return _orchestrator(
            load_result=load_result,
            display_context=display_context,
            display=display,
            mode=mode,
            workspace_factory=workspace_factory,
            emit_factory=emit_factory,
            invoke_remediation_agent_factory=invoke_remediation_agent_factory,
            on_agents_start=on_agents_start,
        )
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
        logger.opt(exception=True).warning(
            "project-policy preflight could not run; continuing the development run"
        )
        return _EXIT_PREFLIGHT if mode.exits_after() else _EXIT_SUCCESS


def _detail_text(label: str, detail: str) -> Text:
    text = Text()
    text.append(f"  {label}: ")
    text.append(detail)
    return text


@broker_secret_scope()
@one_probe_allowance_per_run()
def run_pipeline(
    request: RunPipelineRequest | None = None,
    *,
    display_context: DisplayContext | None = None,
    pro_hooks: ProPipelineHooks | None = None,
    model_identity: MultimodalModelIdentity | None = None,
    **kwargs: Unpack[_LegacyRunPipelineKwargs],
) -> int:
    mint_and_protect_broker_secret()
    ctx = display_context if display_context is not None else make_display_context()
    if request is None:
        manifest_from_kwargs = kwargs.get("parallel_worker_manifest")
        request = RunPipelineRequest(
            config_path=kwargs.get("config_path"),
            cli_overrides=kwargs.get("cli_overrides"),
            dry_run=kwargs.get("dry_run", False),
            resume=kwargs.get("resume", False),
            verbosity=kwargs.get("verbosity"),
            counter_overrides=kwargs.get("counter_overrides"),
            parallel_worker_manifest=(
                Path(manifest_from_kwargs)
                if isinstance(manifest_from_kwargs, str)
                else manifest_from_kwargs
            ),
            pro_hooks=pro_hooks,
            model_identity=model_identity,
        )
    effective_request = request._replace(
        pro_hooks=pro_hooks if pro_hooks is not None else request.pro_hooks,
        model_identity=model_identity if model_identity is not None else request.model_identity,
    )
    effective_counter_overrides = effective_request.counter_overrides or {}
    effective_parallel_worker_manifest = effective_request.parallel_worker_manifest
    if effective_parallel_worker_manifest is None:
        manifest_from_env = ctx.env.get(str(RALPH_PARALLEL_WORKER_MANIFEST_ENV))
        if manifest_from_env:
            effective_parallel_worker_manifest = Path(manifest_from_env)

    if effective_parallel_worker_manifest is not None:
        return run_parallel_worker_from_manifest(
            manifest_path=effective_parallel_worker_manifest,
            display_context=ctx,
            model_identity=effective_request.model_identity,
            pro_hooks=effective_request.pro_hooks,
        )

    def say(text: str) -> None:
        if effective_request.verbosity is Verbosity.QUIET:
            logger.error(text)
        else:
            resolve_active_display(None, ctx).emit_warning(text)

    with only_run_in(_run_folder(), say) as free:
        if not free:
            return EXIT_FOLDER_IN_USE
        try:
            return _run_in_folder(effective_request, effective_counter_overrides, ctx)
        except KeyboardInterrupt:
            try:
                handle_keyboard_interrupt_at_cli()
            except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
                logger.warning("Could not stop every agent after Ctrl+C", exc_info=True)
            raise


def _run_in_folder(
    effective_request: RunPipelineRequest,
    effective_counter_overrides: dict[str, int],
    ctx: DisplayContext,
) -> int:
    load_result = _load_configuration(
        effective_request.config_path,
        effective_request.cli_overrides or {},
        effective_request.resume,
        display_context=ctx,
    )
    if isinstance(load_result, int):
        return load_result
    preflight_result = _run_preflight_checks(
        _PreflightRequest(
            config=load_result.config,
            workspace_scope=load_result.workspace_scope,
            policy_bundle=load_result.policy_bundle,
            initial_state=load_result.initial_state,
            counter_overrides=effective_counter_overrides,
            parallel_worker_manifest=effective_request.parallel_worker_manifest,
        ),
        display_context=ctx,
    )

    if preflight_result != _EXIT_SUCCESS:
        return preflight_result

    validated_mcp_servers = None

    def _validate_the_servers_again() -> None:
        nonlocal validated_mcp_servers
        validated_mcp_servers = None

    if load_result.workspace_scope is not None:
        validated_mcp_servers = effective_session_mcp_servers(load_result.workspace_scope.root)
        if load_result.initial_state is not None:
            root = load_result.workspace_scope.root
            target = resolve_integration_target(load_result.config, root)
            resume_agent_work(root, target)
            fold_agent_commits_before_integration(root, target)
        _sync_shipped_skills_on_pipeline_run(
            workspace_root=load_result.workspace_scope.root,
            keep_run_id=load_result.run_id,
            retention_max_age_seconds=load_result.config.general.retention_max_age_days * 86400.0,
        )
        _warn_if_capabilities_degraded(ctx, load_result.workspace_scope.root)

    active_display: ParallelDisplay | None = None
    if load_result.workspace_scope is not None:
        active_display = resolve_active_display(None, ctx)
        active_display.start()
        with UnchargedTime(
            load_result.initial_state, load_result.workspace_scope.root
        ) as uncharged:
            policy_readiness_result = _run_project_policy_readiness(
                load_result=load_result,
                display_context=ctx,
                display=active_display,
                mode=effective_request.policy_mode,
                on_agents_start=_validate_the_servers_again,
            )
        load_result = load_result._replace(initial_state=uncharged.state)
        if effective_request.policy_mode.exits_after():
            active_display.stop()
            return policy_readiness_result
        if policy_readiness_result != _EXIT_SUCCESS:
            logger.warning(
                "project-policy preflight returned {}; continuing the run anyway",
                policy_readiness_result,
            )

    try:
        if effective_request.dry_run:
            if active_display is not None:
                active_display.stop()
            print_dry_run(
                load_result.initial_state,
                load_result.config,
                load_result.policy_bundle,
                display_context=ctx,
            )
            return _EXIT_SUCCESS
        with ExitStack() as _stack:
            _maybe_enter_process_view(_stack)
            return _execute_pipeline(
                _ExecutePipelineRequest(
                    config=load_result.config,
                    initial_state=load_result.initial_state,
                    policy_bundle=load_result.policy_bundle,
                    verbosity=effective_request.verbosity,
                    counter_overrides=effective_counter_overrides,
                    config_path=effective_request.config_path,
                    cli_overrides=effective_request.cli_overrides,
                    parallel_worker_manifest=effective_request.parallel_worker_manifest,
                    pro_hooks=effective_request.pro_hooks,
                    model_identity=effective_request.model_identity,
                    validated_mcp_servers=validated_mcp_servers,
                ),
                display_context=ctx,
                display=active_display,
                display_is_active=active_display is not None,
            )
    finally:
        _unregister_active_run(load_result)


def _unregister_active_run(load_result: _LoadResult) -> None:
    if load_result.workspace_scope is None:
        return
    try:
        from ralph.workspace.agent_dir_retention import unregister_active_run

        unregister_active_run(load_result.workspace_scope.root, load_result.run_id)
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError) as exc:
        logger.debug("Active-run unregistration failed (non-fatal): {}", exc)


validate_loaded_policy_bundle = _validate_loaded_policy_bundle
state = _state
invalidate_pipeline_state_if_prompt_changed = _invalidate_pipeline_state_if_prompt_changed
