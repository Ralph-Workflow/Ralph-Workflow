from __future__ import annotations

import asyncio
import os
import signal
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Final, Protocol, cast

from loguru import logger

from ralph.agents.invoke.agent_temp_dir import contained_run_env, private_agent_tmpdir
from ralph.agents.registry import AgentRegistry
from ralph.agents.subprocess_executor import SubprocessAgentExecutor
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.executor.process import TIMEOUT_EXIT_CODE, run_process_async
from ralph.failure_digest import without_passing_reports
from ralph.interrupt.asyncio_bridge import SignalBridge, install_signal_handlers
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND, FileBackend
from ralph.mcp.artifacts.handoffs import handoff_path_for_artifact
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.mcp.server.factory_impl import DynamicBindingMcpServerFactory
from ralph.mcp.session_plan import SessionMcpPlan, SessionModelOpts, build_session_mcp_plan
from ralph.pipeline import checkpoint as ckpt
from ralph.pipeline.chain_identity import (
    phase_session_identity,
    resolve_phase_session_transport,
)
from ralph.pipeline.effects import FanOutEffect
from ralph.pipeline.events import (
    PhaseFailureEvent,
    PipelineEvent,
    PostFanoutVerificationEvent,
    WorkerFailedEvent,
)
from ralph.pipeline.gate_failure_lines import excerpt_of_failures
from ralph.pipeline.gate_output import readable_gate_output
from ralph.pipeline.gate_slot_runner import RUNNER_MODULE
from ralph.pipeline.parallel import coordinator
from ralph.pipeline.parallel.mode import SameWorkspaceContext
from ralph.pipeline.parallel.worker_manifest import ParallelWorkerManifest
from ralph.pipeline.parallel.worker_runtime import build_worker_runtime_paths
from ralph.pipeline.publication_gate import (
    PUBLICATION_GATE_TIMEOUT_SECONDS,
    resolve_publication_gate,
)
from ralph.pipeline.publication_gate_slots import GATE_SLOT_WAIT_SECONDS
from ralph.pipeline.reducer import reduce as reducer_reduce
from ralph.pipeline.verification_result import VerificationResult
from ralph.pipeline.worker_state import WorkerStatus
from ralph.process.session_orphan_reaper import reaped_process_scope
from ralph.project_policy._time_budget_contract import declared_verify_limit
from ralph.project_policy.verify_command import VERIFICATION_POLICY_RELPATH, VERIFY_COMMAND_FACT
from ralph.prompts.payload_refs import sanitize_surrogates
from ralph.workspace import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path

    from rich.console import Console

    from ralph.agents.executor import AgentExecutor
    from ralph.config.enums import AgentTransport
    from ralph.config.models import UnifiedConfig
    from ralph.display.parallel_display import ParallelDisplay
    from ralph.executor.process import ProcessResult
    from ralph.mcp.server.factory import McpServerFactory
    from ralph.pipeline.factory import PipelineDeps
    from ralph.pipeline.parallel import coordinator as parallel_coordinator
    from ralph.pipeline.state import PipelineState
    from ralph.pipeline.work_units import WorkUnit
    from ralph.policy.models import PipelinePolicy, PolicyBundle
    from ralph.recovery.controller import RecoveryController
    from ralph.workspace.scope import WorkspaceScope


if TYPE_CHECKING:

    class _PipelineSubscriberLike(Protocol):
        def notify(self, state: PipelineState) -> None: ...

    class _InstallSignalHandlersFn(Protocol):
        def __call__(self, *args: object, **kwargs: object) -> Callable[[], None] | None: ...

    class _ExecutorFactory(Protocol):
        def __call__(self, *args: object, **kwargs: object) -> AgentExecutor: ...

    class _McpFactory(Protocol):
        def __call__(self, *args: object, **kwargs: object) -> McpServerFactory: ...

    class _RunProcessAsyncFn(Protocol):
        async def __call__(self, *args: object, **kwargs: object) -> ProcessResult: ...

    class _ReducerReduceFn(Protocol):
        def __call__(self, *args: object, **kwargs: object) -> tuple[PipelineState, object]: ...


_MOST_OUTPUT_CHARS: Final[int] = 6000


@dataclass(frozen=True)
class _FanOutCtx:
    effect: FanOutEffect
    state: PipelineState
    display: ParallelDisplay
    policy_bundle: PolicyBundle
    workspace_scope: WorkspaceScope
    repo_root: Path
    pipeline_subscriber: _PipelineSubscriberLike | None
    config: UnifiedConfig | None
    config_path: Path | None
    cli_overrides: dict[str, object] | None
    monitor_stop_cb: Callable[[], None] | None
    install_signal_handlers_fn: _InstallSignalHandlersFn | None = None
    executor_cls: _ExecutorFactory | None = None
    mcp_factory_cls: _McpFactory | None = None
    run_process_async_fn: _RunProcessAsyncFn | None = None
    reducer_reduce_fn: _ReducerReduceFn | None = None
    pipeline_deps: PipelineDeps | None = None


def _notify_subscriber(subscriber: _PipelineSubscriberLike | None, state: PipelineState) -> None:
    if subscriber is not None:
        subscriber.notify(state)


def _recovery_owner(ctx: _FanOutCtx) -> RecoveryController | None:
    if ctx.pipeline_deps is None:
        return None
    return ctx.pipeline_deps.recovery_controller


def _save_checkpoint_or_log(ctx: _FanOutCtx, state: PipelineState, *, message: str) -> None:
    try:
        ckpt.save(state, ckpt.run_state_path(ctx.workspace_scope.root))
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.exception(message, phase=state.phase, err=exc)


def _unsuccessful(timed_out: bool) -> str:
    return "ran out of time" if timed_out else "failed"


def write_parallel_development_summary(
    workspace_scope: WorkspaceScope,
    effect: FanOutEffect,
    state: PipelineState,
    verification: VerificationResult | None = None,
) -> None:
    v = verification or VerificationResult(ran=False, passed=None, exit_code=None)
    workers: list[dict[str, object]] = []
    for unit in effect.work_units:
        uid = unit.unit_id
        ws = state.worker_states.get(uid)
        artifact_dir = workspace_scope.root / ".agent" / "workers" / uid / "artifacts"
        artifact_count = len(list(artifact_dir.glob("*.md"))) if artifact_dir.exists() else 0

        if ws is None:
            status = "failed"
            final_message: str | None = "Worker state not recorded"
        elif ws.status == WorkerStatus.SUCCEEDED:
            status = "succeeded"
            final_message = None
        elif ws.status == WorkerStatus.CANCELLED:
            status = "cancelled"
            final_message = ws.error_message
        elif ws.status == WorkerStatus.FAILED:
            err = ws.error_message or ""
            status = "blocked" if err.startswith("Blocked by") else "failed"
            final_message = ws.error_message
        else:
            status = "failed"
            final_message = ws.error_message

        workers.append(
            {
                "unit_id": uid,
                "status": status,
                "artifact_count": artifact_count,
                "final_message": final_message,
            }
        )

    any_failed = any(w["status"] in ("failed", "cancelled", "blocked") for w in workers)
    all_succeeded = not any_failed and len(workers) > 0

    if v.ran and not v.passed:
        workers.append(
            {
                "unit_id": "__verify__",
                "status": "failed",
                "artifact_count": 0,
                "final_message": f"workspace verification {_unsuccessful(v.timed_out)}",
            }
        )
        any_failed = True
        all_succeeded = False

    summary: dict[str, object] = {
        "workers": workers,
        "any_failed": any_failed,
        "all_succeeded": all_succeeded,
        "verification": {
            "ran": v.ran,
            "passed": v.passed,
            "exit_code": v.exit_code,
            "timed_out": v.timed_out,
        },
    }

    markdown = sanitize_surrogates(_render_parallel_summary_markdown(summary))
    agent_artifacts = workspace_scope.root / ".agent" / "artifacts"
    summary_path = agent_artifacts / "parallel_development_summary.md"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_if_changed(DEFAULT_FILE_BACKEND, summary_path, markdown, encoding="utf-8")
    logger.debug(
        "Wrote parallel_development_summary.md: any_failed={f} all_succeeded={s}",
        f=any_failed,
        s=all_succeeded,
    )

    write_parallel_summary_handoff(workspace_scope.root, summary)


def write_parallel_summary_handoff(
    workspace_root: Path,
    summary: Mapping[str, object],
    *,
    backend: FileBackend = DEFAULT_FILE_BACKEND,
) -> str | None:
    relative_path = handoff_path_for_artifact("parallel_development_summary")
    if relative_path is None:
        return None
    destination = workspace_root / relative_path
    write_text_if_changed(
        backend,
        destination,
        sanitize_surrogates(_render_parallel_summary_markdown(summary)),
        encoding="utf-8",
        prepare_write=lambda: backend.mkdir(destination.parent, parents=True, exist_ok=True),
    )
    return relative_path


def _render_parallel_summary_markdown(content: Mapping[str, object]) -> str:
    lines = ["# Parallel Development Summary"]

    workers = content.get("workers")
    if isinstance(workers, list) and workers:
        lines.extend(["", "## Workers"])
        for w in workers:
            if not isinstance(w, dict):
                continue
            uid = w.get("unit_id", "?")
            status = w.get("status", "unknown")
            artifact_count = w.get("artifact_count", 0)
            final_message = w.get("final_message")
            entry = f"- **{uid}**: {status} ({artifact_count} artifact(s))"
            if final_message:
                entry += f" — {final_message}"
            lines.append(entry)

    any_failed = content.get("any_failed", False)
    all_succeeded = content.get("all_succeeded", False)
    lines.extend(
        [
            "",
            "## Status",
            "",
            f"- any_failed: {str(any_failed).lower()}",
            f"- all_succeeded: {str(all_succeeded).lower()}",
        ]
    )

    verification = content.get("verification")
    if isinstance(verification, dict):
        ran = verification.get("ran", False)
        passed = verification.get("passed")
        exit_code = verification.get("exit_code")
        lines.extend(["", "## Verification"])
        if ran:
            outcome = _unsuccessful(verification.get("timed_out") is True)
            result = "passed" if passed else f"{outcome} (exit code {exit_code})"
            lines.extend(["", f"Ran: yes — {result}"])
        else:
            lines.extend(["", "Ran: no"])

    return "\n".join(lines).rstrip() + "\n"


def _parallel_display_cls() -> type[ParallelDisplay]:
    module = import_module("ralph.display.parallel_display")
    return cast("type[ParallelDisplay]", module.ParallelDisplay)


def _fan_out_display_and_subscriber(
    display: ParallelDisplay,
    pipeline_subscriber: _PipelineSubscriberLike | None,
    dashboard_subscriber: _PipelineSubscriberLike | None,
) -> tuple[ParallelDisplay, _PipelineSubscriberLike | None]:
    parallel_display_cls = _parallel_display_cls()
    if isinstance(display, parallel_display_cls):
        parallel_display = display
    else:
        console = cast("Console | None", getattr(display, "console", None))
        parallel_display = parallel_display_cls(make_display_context(console=console))
    effective_subscriber = dashboard_subscriber or pipeline_subscriber
    if effective_subscriber is None and hasattr(parallel_display, "subscriber"):
        effective_subscriber = cast(
            "_PipelineSubscriberLike | None",
            getattr(parallel_display, "subscriber", None),
        )
    return parallel_display, effective_subscriber


def build_session_mcp_plan_for_phase(
    effect: FanOutEffect,
    policy_bundle: PolicyBundle,
    workspace_scope: WorkspaceScope,
    config: UnifiedConfig | None,
) -> tuple[SessionMcpPlan, str]:
    phase_def = policy_bundle.pipeline.phases.get(effect.phase)

    _effect_drain = cast("str | None", getattr(effect, "drain", None))
    drain: str = (
        cast("str", _effect_drain)
        or (phase_def.drain if phase_def and hasattr(phase_def, "drain") else None)
        or effect.phase
        or "development"
    )

    candidate_agents: list[str] = []
    if phase_def is not None:
        drain_binding = policy_bundle.agents.agent_drains.get(drain)
        if drain_binding is not None:
            chain_config = policy_bundle.agents.agent_chains.get(drain_binding.chain)
            if chain_config is not None and chain_config.agents:
                candidate_agents = list(chain_config.agents)
    agent_name: str | None = candidate_agents[0] if candidate_agents else None

    agent_config = None
    if isinstance(agent_name, str) and agent_name and config is not None:
        registry = AgentRegistry.from_config(config)
        agent_config = registry.get(agent_name)

    _transport_raw = cast("object", getattr(agent_config, "transport", None))
    transport = cast("AgentTransport | None", _transport_raw) if agent_config is not None else None
    _model_flag_raw = cast("object", getattr(agent_config, "model_flag", None))
    model_flag = cast("str | None", _model_flag_raw) if agent_config is not None else None
    chain_transport, chain_is_ambiguous = resolve_phase_session_transport(candidate_agents, config)
    transport, model_flag = phase_session_identity(
        transport, model_flag, chain_transport, chain_is_ambiguous=chain_is_ambiguous
    )

    return build_session_mcp_plan(
        transport=transport,
        drain=drain,
        workspace_path=workspace_scope.root,
        agents_policy=policy_bundle.agents,
        model_opts=SessionModelOpts(model_flag=model_flag),
    ), drain


def _fan_out_worker_context(
    *,
    workspace_scope: WorkspaceScope,
    repo_root: Path,
    bridge: SignalBridge,
    session_drain: str,
    worker_commands: dict[str, tuple[str, ...]],
    worker_manifest_paths: dict[str, Path],
    session_mcp_plan: SessionMcpPlan,
    executor_cls: _ExecutorFactory | None = None,
    mcp_factory_cls: _McpFactory | None = None,
) -> tuple[AgentExecutor, parallel_coordinator.WorkerContext]:
    _executor_cls = (
        executor_cls
        if executor_cls is not None
        else cast("_ExecutorFactory", SubprocessAgentExecutor)
    )
    _mcp_factory_cls = (
        mcp_factory_cls
        if mcp_factory_cls is not None
        else cast("_McpFactory", DynamicBindingMcpServerFactory)
    )
    executor = _executor_cls(parallel_worker_command(), signal_bridge=bridge)
    workspace = FsWorkspace(
        workspace_scope.root,
        allowed_roots=workspace_scope.allowed_roots,
    )
    worker_namespace_root = repo_root / ".agent" / "workers"
    worker_namespace_root.mkdir(parents=True, exist_ok=True)
    return executor, coordinator.WorkerContext(
        log=coordinator.WorkerLog(
            log_dir=workspace_scope.root / ".agent" / "logs",
            run_id=str(uuid.uuid4()),
        ),
        same_workspace=SameWorkspaceContext(
            repo_root=repo_root,
            mcp_factory=_mcp_factory_cls(workspace=workspace),
            executor_command=parallel_worker_command(),
            worker_commands=worker_commands,
            signal_bridge=bridge,
            worker_namespace_root=worker_namespace_root,
            worker_manifest_paths=worker_manifest_paths,
            session_drain=session_drain,
            session_capabilities=session_mcp_plan.capabilities,
            session_model_identity=session_mcp_plan.model_identity,
            session_capability_profile=session_mcp_plan.capability_profile,
        ),
    )


def _persist_parallel_worker_manifests(
    *,
    effect: FanOutEffect,
    repo_root: Path,
    session_drain: str,
    config_path: Path | None = None,
    cli_overrides: dict[str, object] | None = None,
) -> dict[str, Path]:
    worker_namespace_root = repo_root / ".agent" / "workers"
    manifests: dict[str, Path] = {}
    for unit in effect.work_units:
        worker_namespace = worker_namespace_root / unit.unit_id
        worker_namespace.mkdir(parents=True, exist_ok=True)
        runtime_paths = build_worker_runtime_paths(
            workspace_root=repo_root,
            worker_namespace=worker_namespace,
            phase=effect.phase,
        )
        manifest = ParallelWorkerManifest(
            unit_id=unit.unit_id,
            description=unit.description,
            allowed_directories=list(unit.allowed_directories),
            paths=list(unit.paths),
            step_ids=list(unit.step_ids),
            phase=effect.phase,
            drain=session_drain,
            config_path=str(config_path) if config_path is not None else None,
            cli_overrides=dict(cli_overrides or {}),
            worker_namespace=str(worker_namespace),
            worker_artifact_dir=str(worker_namespace / "artifacts"),
            prompt_file=str(runtime_paths.prompt_dump_path),
            workspace_root=str(repo_root),
        )
        manifest_path = worker_namespace / "worker-manifest.json"
        write_text_if_changed(
            DEFAULT_FILE_BACKEND,
            manifest_path,
            manifest.model_dump_json(indent=2),
            encoding="utf-8",
        )
        manifests[unit.unit_id] = manifest_path
    return manifests


def _worker_commands_from_manifests(
    manifest_paths: dict[str, Path],
) -> dict[str, tuple[str, ...]]:
    return {
        unit_id: parallel_worker_command(manifest_path)
        for unit_id, manifest_path in manifest_paths.items()
    }


def _cleared_after_successful_wave(state: PipelineState) -> PipelineState:
    worker_states = state.worker_states
    if worker_states and all(ws.status == WorkerStatus.SUCCEEDED for ws in worker_states.values()):
        return state.with_parallel_execution_cleared()
    return state


def _resume_fan_out_state(
    state: PipelineState,
    effect: FanOutEffect,
    pipeline_policy: PipelinePolicy,
    subscriber: _PipelineSubscriberLike | None,
    *,
    reducer_reduce_fn: _ReducerReduceFn | None = None,
) -> tuple[PipelineState, tuple[WorkUnit, ...]]:
    _reduce = (
        reducer_reduce_fn
        if reducer_reduce_fn is not None
        else cast("_ReducerReduceFn", reducer_reduce)
    )
    resumed_state, _ = _reduce(state, PipelineEvent.WORKERS_RESUMED, pipeline_policy)
    _notify_subscriber(subscriber, resumed_state)
    completed_ids = {
        uid
        for uid, ws in resumed_state.worker_states.items()
        if ws.status == WorkerStatus.SUCCEEDED
    }
    resume_units = tuple(
        unit.model_copy(
            update={
                "dependencies": [
                    dependency
                    for dependency in unit.dependencies
                    if dependency not in completed_ids
                ],
            }
        )
        for unit in effect.work_units
        if unit.unit_id not in completed_ids
    )
    return resumed_state, resume_units


def _runnable_check_command(root: Path, display: ParallelDisplay) -> str | None:
    declaration = resolve_publication_gate(root)
    if declaration is not None and declaration.command is not None:
        return declaration.command
    missing = "no" if declaration is None else "no runnable"
    display.emit(
        "run",
        f"no check after the parallel workers: {VERIFICATION_POLICY_RELPATH} declares "
        f"{missing} {VERIFY_COMMAND_FACT}",
    )
    return None


def _time_for_the_check(root: Path) -> float:
    try:
        policy = (root / VERIFICATION_POLICY_RELPATH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return PUBLICATION_GATE_TIMEOUT_SECONDS
    return max(PUBLICATION_GATE_TIMEOUT_SECONDS, declared_verify_limit(policy))


def _why_it_failed(raw: str) -> str:
    output = readable_gate_output(raw).strip()
    return excerpt_of_failures(without_passing_reports(output)) or output[-_MOST_OUTPUT_CHARS:]


async def _run_post_fanout_verification(ctx: _FanOutCtx, command: str) -> VerificationResult:
    run = (
        ctx.run_process_async_fn
        if ctx.run_process_async_fn is not None
        else cast("_RunProcessAsyncFn", run_process_async)
    )
    logger.info("Running the project check `{}` after the parallel workers", command)
    limit = GATE_SLOT_WAIT_SECONDS + _time_for_the_check(ctx.workspace_scope.root)
    clock = ctx.pipeline_deps.monotonic if ctx.pipeline_deps is not None else time.monotonic
    started = clock()
    with (
        private_agent_tmpdir() as tmpdir,
        reaped_process_scope("gate", owner_pid=os.getpid()) as scope_env,
    ):
        finished = await run(
            sys.executable,
            ("-P", "-m", RUNNER_MODULE, "--", "sh", "-c", f"exec 2>&1\n{command}"),
            cwd=ctx.workspace_scope.root,
            env={**scope_env, **contained_run_env(tmpdir)},
            timeout=limit,
            label="publication-gate",
        )
    if finished.returncode == 0:
        return VerificationResult(ran=True, passed=True, exit_code=0)
    timed_out = finished.returncode == TIMEOUT_EXIT_CODE and clock() - started >= limit
    return VerificationResult(
        ran=True,
        passed=False,
        exit_code=finished.returncode,
        error=(
            f"Post-fanout workspace verification `{command}` was stopped by Ralph Workflow after "
            f"{limit / 60:.0f} minutes and has no result: time ran out. That includes "
            "waiting for other checks. If it needs longer, "
            f"declare `verification_enforced_limit` in {VERIFICATION_POLICY_RELPATH}"
            if timed_out
            else f"Post-fanout workspace verification failed: `{command}` "
            f"(exit {finished.returncode}): {_why_it_failed(finished.stdout or finished.stderr)}"
        ),
        timed_out=timed_out,
    )


async def _check_after_workers(
    ctx: _FanOutCtx, current: PipelineState, any_worker_failed: bool
) -> VerificationResult:
    skipped = VerificationResult(ran=False, passed=None, exit_code=None)
    if not ctx.effect.run_post_fanout_verification:
        return skipped
    if any_worker_failed:
        logger.debug("Post-fanout verification skipped: one or more workers failed in this wave")
        return skipped
    command = _runnable_check_command(ctx.workspace_scope.root, ctx.display)
    if command is None:
        return skipped
    _save_checkpoint_or_log(
        ctx,
        current,
        message="Checkpoint save failed before verification in phase={phase}: {err}",
    )
    return await _run_post_fanout_verification(ctx, command)


def _after_the_check(
    ctx: _FanOutCtx,
    current: PipelineState,
    verification: VerificationResult,
    reduce_event: _ReducerReduceFn,
) -> PipelineState:
    if not verification.ran:
        return current
    if verification.error is not None:
        logger.error("{}", verification.error)
    checked, _ = reduce_event(
        current,
        PostFanoutVerificationEvent(
            success=verification.passed is True,
            exit_code=verification.exit_code or 0,
            error=verification.error,
        ),
        ctx.policy_bundle.pipeline,
    )
    _notify_subscriber(ctx.pipeline_subscriber, checked)
    return checked


def _recovered_from_a_crash(
    ctx: _FanOutCtx, current: PipelineState, exc: BaseException, reduce_event: _ReducerReduceFn
) -> PipelineState:
    logger.exception(
        "Fan-out execution crashed in phase={phase}: {err}",
        phase=current.phase,
        err=exc,
    )
    failure_event = PhaseFailureEvent(
        phase=current.phase,
        reason=f"Fan-out execution crashed: {type(exc).__name__}: {exc}",
        recoverable=True,
    )
    recovered, _ = reduce_event(
        current,
        failure_event,
        ctx.policy_bundle.pipeline,
        recovery=_recovery_owner(ctx),
    )
    _notify_subscriber(ctx.pipeline_subscriber, recovered)
    _save_checkpoint_or_log(
        ctx,
        recovered,
        message=("Checkpoint save failed while recording fan-out recovery in phase={phase}: {err}"),
    )
    return recovered


async def _run_fan_out_async(ctx: _FanOutCtx) -> tuple[PipelineState, bool]:
    current = ctx.state
    _reduce = (
        ctx.reducer_reduce_fn
        if ctx.reducer_reduce_fn is not None
        else cast("_ReducerReduceFn", reducer_reduce)
    )
    _install = (
        ctx.install_signal_handlers_fn
        if ctx.install_signal_handlers_fn is not None
        else cast("_InstallSignalHandlersFn", install_signal_handlers)
    )
    loop = asyncio.get_running_loop()
    bridge = SignalBridge()
    if ctx.monitor_stop_cb is not None:
        bridge._connectivity_stop = ctx.monitor_stop_cb
    root_task = cast("asyncio.Task[object] | None", asyncio.current_task())
    if root_task is None:
        raise RuntimeError("root_task is None")
    teardown_fn: Callable[[], None] | None = None
    try:
        teardown_fn = _install(loop, root_task, bridge)
        session_mcp_plan, session_drain = build_session_mcp_plan_for_phase(
            effect=ctx.effect,
            policy_bundle=ctx.policy_bundle,
            workspace_scope=ctx.workspace_scope,
            config=ctx.config,
        )
        worker_manifest_paths = _persist_parallel_worker_manifests(
            effect=ctx.effect,
            repo_root=ctx.repo_root,
            session_drain=session_drain,
            config_path=ctx.config_path,
            cli_overrides=ctx.cli_overrides,
        )
        worker_commands = _worker_commands_from_manifests(worker_manifest_paths)
        executor, worker_ctx = _fan_out_worker_context(
            workspace_scope=ctx.workspace_scope,
            repo_root=ctx.repo_root,
            bridge=bridge,
            session_drain=session_drain,
            worker_commands=worker_commands,
            worker_manifest_paths=worker_manifest_paths,
            session_mcp_plan=session_mcp_plan,
            executor_cls=ctx.executor_cls,
            mcp_factory_cls=ctx.mcp_factory_cls,
        )
        seeded_state = (
            ctx.state
            if ctx.state.work_units
            else ctx.state.copy_with(work_units=ctx.effect.work_units)
        )
        current, resume_units = _resume_fan_out_state(
            seeded_state,
            ctx.effect,
            ctx.policy_bundle.pipeline,
            ctx.pipeline_subscriber,
            reducer_reduce_fn=_reduce,
        )
        fan_out_events = (
            await coordinator.run_fan_out(
                effect=FanOutEffect(
                    work_units=resume_units,
                    max_workers=ctx.effect.max_workers,
                    phase=ctx.effect.phase,
                ),
                executor=executor,
                display=ctx.display,
                ctx=worker_ctx,
            )
            if resume_units
            else [PipelineEvent.ALL_WORKERS_COMPLETE]
        )
        for ev in fan_out_events:
            if ev != PipelineEvent.ALL_WORKERS_COMPLETE:
                current, _ = _reduce(current, ev, ctx.policy_bundle.pipeline)
                _notify_subscriber(ctx.pipeline_subscriber, current)
        wave_state = current
        any_worker_failed = any(isinstance(ev, WorkerFailedEvent) for ev in fan_out_events)
        verification = await _check_after_workers(ctx, current, any_worker_failed)
        if PipelineEvent.ALL_WORKERS_COMPLETE in fan_out_events:
            current, _ = _reduce(
                current, PipelineEvent.ALL_WORKERS_COMPLETE, ctx.policy_bundle.pipeline
            )
            _notify_subscriber(ctx.pipeline_subscriber, current)
        current = _after_the_check(
            ctx, _cleared_after_successful_wave(current), verification, _reduce
        )
        _save_checkpoint_or_log(
            ctx,
            current,
            message="Checkpoint save failed after fan-out in phase={phase}: {err}",
        )
        write_parallel_development_summary(
            ctx.workspace_scope, ctx.effect, wave_state, verification
        )
        all_workers_succeeded = (
            len(wave_state.worker_states) == len(ctx.effect.work_units)
            and bool(wave_state.worker_states)
            and all(
                worker.status == WorkerStatus.SUCCEEDED
                for worker in wave_state.worker_states.values()
            )
        )
        return current, all_workers_succeeded and verification.passed is not False
    except KeyboardInterrupt:
        raise
    except (OSError, RuntimeError, ValueError, KeyError, SystemExit) as exc:
        return _recovered_from_a_crash(ctx, current, exc, _reduce), False
    finally:
        if teardown_fn is not None:
            try:
                teardown_fn()
            except (OSError, RuntimeError, ValueError, KeyError):
                logger.debug("install_signal_handlers teardown raised")


@contextmanager
def _sigterm_waits_for_the_landing() -> Iterator[None]:
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    received = threading.Event()
    before = signal.signal(signal.SIGTERM, lambda _signum, _frame: received.set())
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before or signal.SIG_DFL)
    if received.is_set():
        raise KeyboardInterrupt


def execute_fan_out_sync(
    *,
    effect: FanOutEffect,
    state: PipelineState,
    display: ParallelDisplay,
    pipeline_deps: PipelineDeps | None = None,
    **opts: object,
) -> PipelineState:
    policy_bundle = cast("PolicyBundle", opts["policy_bundle"])
    workspace_scope = cast("WorkspaceScope", opts["workspace_scope"])
    pipeline_subscriber = cast("_PipelineSubscriberLike | None", opts.get("pipeline_subscriber"))
    dashboard_subscriber = cast("_PipelineSubscriberLike | None", opts.get("dashboard_subscriber"))
    config = cast("UnifiedConfig | None", opts.get("config"))
    config_path = cast("Path | None", opts.get("config_path"))
    cli_overrides = cast("dict[str, object] | None", opts.get("cli_overrides"))
    monitor_stop_cb = cast("Callable[[], None] | None", opts.get("_monitor_stop_cb"))
    install_fn = cast("_InstallSignalHandlersFn | None", opts.get("_install_signal_handlers"))
    executor_cls = cast("_ExecutorFactory | None", opts.get("_executor_cls"))
    mcp_factory_cls = cast("_McpFactory | None", opts.get("_mcp_factory_cls"))
    run_process_fn = cast("_RunProcessAsyncFn | None", opts.get("_run_process_async"))
    reducer_fn = cast("_ReducerReduceFn | None", opts.get("_reducer_reduce"))
    on_successful_completion = cast(
        "Callable[[PipelineState], PipelineState] | None", opts.get("_on_successful_completion")
    )

    parallel_display, effective_subscriber = _fan_out_display_and_subscriber(
        display, pipeline_subscriber, dashboard_subscriber
    )
    ctx = _FanOutCtx(
        effect=effect,
        state=state,
        display=parallel_display,
        policy_bundle=policy_bundle,
        workspace_scope=workspace_scope,
        repo_root=workspace_scope.root,
        pipeline_subscriber=effective_subscriber,
        config=config,
        config_path=config_path,
        cli_overrides=cli_overrides,
        monitor_stop_cb=monitor_stop_cb,
        install_signal_handlers_fn=install_fn,
        executor_cls=executor_cls,
        mcp_factory_cls=mcp_factory_cls,
        run_process_async_fn=run_process_fn,
        reducer_reduce_fn=reducer_fn,
        pipeline_deps=pipeline_deps,
    )
    try:
        finished, to_land = asyncio.run(_run_fan_out_async(ctx))
    except asyncio.CancelledError:
        raise KeyboardInterrupt from None
    if not to_land or on_successful_completion is None:
        return finished
    with _sigterm_waits_for_the_landing():
        try:
            return on_successful_completion(finished)
        except (OSError, RuntimeError, ValueError, KeyError, SystemExit) as exc:
            return _recovered_from_a_crash(
                ctx, finished, exc, reducer_fn or cast("_ReducerReduceFn", reducer_reduce)
            )


def parallel_worker_command(manifest_path: Path | None = None) -> tuple[str, ...]:
    command: tuple[str, ...] = (sys.executable, "-E", "-P", "-m", "ralph")
    if manifest_path is None:
        return command
    return (*command, "--parallel-worker-manifest", str(manifest_path))
