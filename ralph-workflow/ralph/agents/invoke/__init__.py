from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import time
from collections import deque
from contextlib import AbstractContextManager
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable
from uuid import uuid4

from loguru import logger

from ralph.agents._agy_upstream_diagnostic import private_agy_cli_log_path
from ralph.agents._broker_secret import broker_secret_scope, parent_broker_secret
from ralph.agents.completion_signals import evaluate_completion
from ralph.agents.invoke._bounded_lines_queue import BoundedLinesQueue
from ralph.agents.invoke._commands import (
    _agent_transport,
    _build_command,
    _command_for_log,
    _interactive_stop_sentinel_path,
    _merge_interactive_settings_json,
    check_agent_available,
)
from ralph.agents.invoke._completion import (
    CompletionCheckOptions,
    attempt_facts_for_failure,
    check_process_result,
    termination_issuer_for_exception,
    termination_issuer_for_fire_reason,
    termination_issuer_for_teardown_issuer,
)
from ralph.agents.invoke._completion_supervision import (
    _wait_for_descendants_then_recheck,
)
from ralph.agents.invoke._completion_termination import AttemptEnded
from ralph.agents.invoke._errors import (
    AgentInactivityTimeoutError,
    AgentInvocationError,
    AgyIncompleteExitError,
    BrokenAgentExitError,
    InactivityTimeoutOpts,
    InteractivePermissionPromptError,
    MissingCredentialsError,
    OpenCodeResumableExitError,
    PiContextExhaustedExitError,
    PiProviderFailureExitError,
    SupervisionInfrastructureError,
    UnsupportedMcpTransportError,
    _IdleStreamTimeoutError,
)
from ralph.agents.invoke._options import (
    InvokeRuntimeOptions,
    _log_workspace_completion,
    _policy_from_options,
    build_invoke_options_from_config,
)
from ralph.agents.invoke._process_reader import (
    ProcessLineReader,
    _raise_on_relay_health_error,
    _read_lines_from_process,
    _run_subprocess_and_read_lines,
    check_broken_agent_timer,
    collect_r7_diagnostic_fields,
)
from ralph.agents.invoke._pty_helpers import (
    _extract_choice_menu_state,
    _interactive_auto_response_for_prompt,
    _is_permission_prompt_line,
    _pending_vt_snapshot_line,
    _permission_prompt_action_message,
    _plan_choice_menu_response,
)
from ralph.agents.invoke._pty_line_reader import PtyLineReader
from ralph.agents.invoke._pty_reader import _run_pty_and_read_lines as _run_pty_and_read_lines_impl
from ralph.agents.invoke._quota_detection import (
    is_provider_quota_output_line,
    is_quota_kill_evidence,
    provider_quota_kill_evidence,
    provider_quota_line_evidence,
    provider_quota_line_matches,
    raise_if_quota_exhausted,
)
from ralph.agents.invoke._quota_exhausted_error import QuotaExhaustedError
from ralph.agents.invoke._runtime_resolvers import RUNTIME_RESOLVERS
from ralph.agents.invoke._runtime_resolvers._cursor_login import usable_login_payload
from ralph.agents.invoke._session import (
    TURN_BOUNDARY_MARKER,
    _bounded_output_lines,
    extract_transport_session_id,
    extract_transport_session_id_from_line,
    extract_transport_text_session_id,
    extract_visible_tui_transport_session_id,
    is_canonical_session_text_line,
    is_whole_canonical_session_line,
    starts_with_canonical_session_marker,
)
from ralph.agents.invoke._session_resume import (
    fresh_session_options,
    recovery_action_for_failure_reason,
    resolve_resume_session_id,
)
from ralph.agents.invoke._types import (
    AgentRunCtx,
    InvokeOptions,
    ProcessReaderCtx,
    PtyExtras,
    ResolvedInvocationRuntime,
    _BuildCommandOptions,
)
from ralph.agents.invoke._workspace import WorkspaceMonitor
from ralph.agents.invoke._workspace_change_classifier import (
    WorkspaceChangeClassifier,
    _normalize_workspace_change_weights,
)
from ralph.agents.invoke._workspace_seams import WorkspaceWatchSeams
from ralph.agents.invoke.agent_scratch import TempRootCensus, scratch_env
from ralph.agents.invoke.agent_scratch_reclaim import settle_attempt_scratch
from ralph.agents.invoke.agent_temp_dir import contained_run_env, private_agent_tmpdir
from ralph.agents.invoke.attempt_supervision import AttemptSupervisor
from ralph.agents.invoke.raw_transcript_attempt import (
    mark_raw_transcript_attempt_start,
    raw_transcript_attempt_text,
)
from ralph.agents.invoke.termination_recorder import TerminationRecorder
from ralph.agents.spec import AgentSpec
from ralph.agents.watchdog_fire_reason import WatchdogFireReason
from ralph.api.opencode import opencode_model_id_from_flag, validate_local_model_support
from ralph.checked_accessors import as_object_dict
from ralph.config._agent_overrides import agent_environment_value, opencode_binary_override
from ralph.config.enums import AgentTransport
from ralph.mcp.artifacts.canonical_submit import _clear_fallback_artifacts
from ralph.mcp.artifacts.completion_receipts import clear_refused_declaration, clear_run_receipts
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.state_db import RunStateDB
from ralph.mcp.protocol.env import AGENT_LABEL_SCOPE_ENV, MCP_RUN_ID_ENV
from ralph.mcp.protocol.startup import (
    PreflightError,
    ensure_no_preflight_error,
    extract_preflight_tool_names,
    initialize_request,
    initialized_notification,
    parse_http_endpoint,
    post_http_jsonrpc_with_session,
    tools_list_request,
)
from ralph.mcp.session_plan import effective_session_mcp_plan_from_servers
from ralph.mcp.tool_contract import canonicalize_tool_names
from ralph.mcp.tools.names import (
    claude_tool_name,
)
from ralph.mcp.transport.agy import load_existing_agy_upstream_servers
from ralph.mcp.transport.claude import load_existing_claude_upstream_servers
from ralph.mcp.transport.codex import prepare_codex_home_with_upstreams
from ralph.mcp.transport.common import (
    mcp_toml_as_upstreams,
    set_upstream_mcp_config,
)
from ralph.mcp.transport.common import (
    merge_mcp_toml_into_upstreams as _merge_mcp_toml_into_upstreams,
)
from ralph.mcp.transport.cursor import (
    load_existing_cursor_upstream_servers,
)
from ralph.mcp.transport.kimi import load_existing_kimi_upstream_servers
from ralph.mcp.transport.nanocoder import (
    build_nanocoder_mcp_config,
    load_existing_nanocoder_upstream_servers,
)
from ralph.mcp.transport.opencode import build_opencode_provider_config
from ralph.mcp.transport.pi import PI_MCP_EXTENSION_ENV, session_limit_env
from ralph.pipeline.events.agent_failure_event import AgentFailureEvent
from ralph.pipeline.status_bar_authority import running_agent_status
from ralph.process.child_liveness import ChildLivenessRegistry
from ralph.process.liveness import DefaultLivenessProbe
from ralph.process.manager import get_process_manager
from ralph.process.session_orphan_reaper import (
    PROCESS_SCOPE_ENV,
    reap_detached_leaks_in,
    reaped_process_scope,
)
from ralph.timeout_defaults import (
    CHILD_EXIT_RECONCILE_SECONDS,
    CHILD_HEARTBEAT_TTL_SECONDS,
    CHILD_PROGRESS_TTL_SECONDS,
    CHILD_STALE_LABEL_TTL_SECONDS,
)
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

    from ralph.agents.catalog import AgentCatalog
    from ralph.agents.execution_state import AgentExecutionState
    from ralph.agents.execution_state._base import BaseExecutionStrategy
    from ralph.agents.registry import AgentRegistry
    from ralph.agents.timeout_clock import Clock
    from ralph.config.models import AgentConfig
    from ralph.mcp.upstream.config import UpstreamMcpServer
    from ralph.process.manager import ManagedProcess, ManagedPtyProcess
    from ralph.process.monitor import SubagentPidSource
    from ralph.process.teardown import ProcessTeardown
    from ralph.workspace.probe import WorkspaceChangeProbe
    from ralph.workspace.protocol import Workspace


@runtime_checkable
class _CatalogModule(Protocol):
    def default_catalog(self) -> AgentCatalog: ...


@runtime_checkable
class _RegistryModule(Protocol):
    AgentRegistry: type[AgentRegistry]


@runtime_checkable
class _ExecutionStateModule(Protocol):
    def strategy_for_command(
        self,
        command: str,
        transport: AgentTransport,
        *,
        label_scope: str | None = None,
        registry: ChildLivenessRegistry | None = None,
        subagent_pid_source: object = None,
    ) -> BaseExecutionStrategy: ...


def default_catalog() -> AgentCatalog:
    module: object = import_module("ralph.agents.catalog")
    if not isinstance(module, _CatalogModule):
        raise TypeError("ralph.agents.catalog does not expose default_catalog")
    return module.default_catalog()


def _registry_module() -> _RegistryModule:
    module: object = import_module("ralph.agents.registry")
    if not isinstance(module, _RegistryModule):
        raise TypeError("ralph.agents.registry does not expose AgentRegistry")
    return module


def strategy_for_command(
    command: str,
    transport: AgentTransport,
    *,
    label_scope: str | None = None,
    registry: ChildLivenessRegistry | None = None,
    subagent_pid_source: SubagentPidSource | None = None,
) -> BaseExecutionStrategy:
    module: object = import_module("ralph.agents.execution_state")
    if not isinstance(module, _ExecutionStateModule):
        raise TypeError("ralph.agents.execution_state does not expose strategy_for_command")
    return module.strategy_for_command(
        command,
        transport,
        label_scope=label_scope,
        registry=registry,
        subagent_pid_source=subagent_pid_source,
    )


def _watch_own_sessions(
    strategy: BaseExecutionStrategy, codex_home: Path | None
) -> BaseExecutionStrategy:
    if codex_home is not None:
        strategy.watch_session_home(codex_home)
    return strategy


def _make_child_registry(opts: InvokeOptions) -> ChildLivenessRegistry:
    return ChildLivenessRegistry(
        progress_ttl=opts.child_progress_ttl_seconds
        if opts.child_progress_ttl_seconds is not None
        else CHILD_PROGRESS_TTL_SECONDS,
        heartbeat_ttl=opts.child_heartbeat_ttl_seconds
        if opts.child_heartbeat_ttl_seconds is not None
        else CHILD_HEARTBEAT_TTL_SECONDS,
        stale_label_ttl=opts.child_stale_label_ttl_seconds
        if opts.child_stale_label_ttl_seconds is not None
        else CHILD_STALE_LABEL_TTL_SECONDS,
        exit_reconcile=opts.child_exit_reconcile_seconds
        if opts.child_exit_reconcile_seconds is not None
        else CHILD_EXIT_RECONCILE_SECONDS,
    )


def _start_workspace_monitor(
    workspace_path: Path | None,
    classifier: WorkspaceChangeClassifier | None = None,
    *,
    factory: Callable[[Path, WorkspaceChangeClassifier | None], WorkspaceMonitor | None] | None = (
        None
    ),
) -> WorkspaceMonitor | None:
    if workspace_path is None:
        return None
    if factory is not None:
        monitor = factory(workspace_path, classifier)
        if monitor is None:
            return None
        monitor.start()
        return monitor
    monitor = WorkspaceMonitor(workspace_path, classifier=classifier)
    monitor.start()
    return monitor


def _stop_workspace_monitor(monitor: WorkspaceMonitor | None) -> None:
    if monitor is not None:
        monitor.stop()


def _shared_interactive_pty_extras(
    transport: AgentTransport,
    opts: InvokeOptions,
    prompt_file: str,
) -> PtyExtras:
    if transport == AgentTransport.CLAUDE_INTERACTIVE:
        return PtyExtras(
            expected_session_id=opts.session_id or opts.initial_session_id,
            stop_sentinel_path=opts.stop_sentinel_path,
            permission_prompt_listener=opts.permission_prompt_listener,
            input_prompt=DEFAULT_FILE_BACKEND.read_text(Path(prompt_file), encoding="utf-8"),
        )
    if transport == AgentTransport.NANOCODER:
        return PtyExtras(
            expected_session_id=opts.session_id,
            input_prompt=DEFAULT_FILE_BACKEND.read_text(Path(prompt_file), encoding="utf-8"),
        )
    return PtyExtras(
        expected_session_id=opts.session_id,
        input_prompt=DEFAULT_FILE_BACKEND.read_text(Path(prompt_file), encoding="utf-8"),
    )


def _run_shared_interactive_pty(
    cmd: list[str],
    ctx: AgentRunCtx,
    opts: InvokeOptions,
    transport: AgentTransport,
    prompt_file: str,
) -> Generator[str, None, AttemptEnded | None]:
    return (
        yield from run_pty_and_read_lines(
            cmd,
            ctx,
            _shared_interactive_pty_extras(transport, opts, prompt_file),
        )
    )


def _clear_session_completion_sentinel(workspace_path: Path, run_id: str) -> None:
    try:
        db = RunStateDB(workspace_path)
    except (OSError, RuntimeError, sqlite3.Error):
        db = None
    if db is not None:
        try:
            try:
                db.delete_completion_sentinel(run_id)
                db.clear_run_receipts(run_id)
            except (OSError, RuntimeError, sqlite3.Error):
                with contextlib.suppress(OSError, RuntimeError, sqlite3.Error):
                    db.mark_completion_sentinel_cleared(run_id)
                with contextlib.suppress(OSError, RuntimeError, sqlite3.Error):
                    db.clear_run_receipts(run_id)
        finally:
            with contextlib.suppress(OSError, RuntimeError, sqlite3.Error):
                db.close()
    sentinel_path = workspace_path / f".agent/completion_seen_{run_id}.json"
    sentinel_path.unlink(missing_ok=True)
    clear_run_receipts(workspace_path, run_id)
    _clear_fallback_artifacts(workspace_path, run_id)


def _apply_upstream_env(
    upstreams: tuple[UpstreamMcpServer, ...],
    workspace_path: Path | None,
    runtime_env: dict[str, str],
    server_env: dict[str, str],
) -> None:
    effective_mcp = effective_session_mcp_plan_from_servers(
        mcp_toml_as_upstreams(workspace_path),
        agent_upstream_servers=upstreams,
    )
    set_upstream_mcp_config(runtime_env, effective_mcp.effective_servers)
    set_upstream_mcp_config(server_env, effective_mcp.effective_servers)


def _prepare_interactive_claude_options(opts: InvokeOptions, config: AgentConfig) -> InvokeOptions:
    if _agent_transport(config) != AgentTransport.CLAUDE_INTERACTIVE:
        return opts
    session_id = opts.session_id or opts.initial_session_id or str(uuid4())
    sentinel_path = opts.stop_sentinel_path or _interactive_stop_sentinel_path(session_id)
    settings_json = _merge_interactive_settings_json(opts.settings_json, sentinel_path)
    return replace(
        opts,
        initial_session_id=session_id,
        settings_json=settings_json,
        stop_sentinel_path=sentinel_path,
    )


def _as_str_object_dict(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    return {key: item for key, item in value.items() if isinstance(key, str)}


def _has_cursor_file_credentials(config_home: Path | None, home: Path | None = None) -> bool:
    auth_paths: list[Path] = []
    if config_home is not None:
        auth_paths.append(config_home / "cursor" / "auth.json")
    if home is not None:
        auth_paths.append(home / ".cursor" / "auth.json")
    for auth_path in auth_paths:
        try:
            payload: object = json.loads(auth_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        try:
            credential_payload = as_object_dict(payload)
        except TypeError:
            continue
        if usable_login_payload(credential_payload):
            return True
    return False


def _observe_probe_before(
    opts: InvokeOptions,
) -> tuple[WorkspaceChangeProbe | None, Workspace | None, str]:
    probe = opts.workspace_probe
    if probe is None:
        return None, None, ""
    probe_workspace = opts.workspace
    if probe_workspace is None and opts.workspace_path is not None:
        probe_workspace = FsWorkspace(opts.workspace_path)
    probe_phase = opts.phase or ""
    if probe_workspace is not None:
        probe.observe_before(probe_phase, probe_workspace)
    return probe, probe_workspace, probe_phase


def _capture_failure_observation(
    probe: WorkspaceChangeProbe | None,
    probe_workspace: Workspace | None,
    probe_phase: str,
    opts: InvokeOptions,
    exc: BaseException,
) -> AgentFailureEvent:
    workspace_changed: bool | None = None
    if probe is not None and probe_workspace is not None and probe_phase:
        workspace_changed = bool(probe.has_changed(probe_phase, probe_workspace))
    observation = AgentFailureEvent(
        phase=probe_phase,
        agent=opts.agent_name or "",
        artifact_valid=False,
        workspace_changed=workspace_changed,
        reason=type(exc).__name__,
        facts=attempt_facts_for_failure(exc),
    )
    sink = opts.failure_observation_sink
    if sink is not None:
        sink(observation)
    return observation


def _transport_requires_pty(config: AgentConfig, transport: AgentTransport) -> bool:
    support = default_catalog().get(config.cmd)
    requires_pty = transport == AgentTransport.AGY
    if support is not None and isinstance(support.spec, AgentSpec):
        requires_pty = requires_pty or support.spec.requires_pty
    return requires_pty


def _run_pty_execution(
    cmd: list[str],
    ctx: AgentRunCtx,
    opts: InvokeOptions,
    transport: AgentTransport,
    prompt_file: str,
) -> Generator[str, None, AttemptEnded | None]:
    if transport in {
        AgentTransport.CLAUDE_INTERACTIVE,
        AgentTransport.NANOCODER,
    }:
        return (yield from _run_shared_interactive_pty(cmd, ctx, opts, transport, prompt_file))
    if transport == AgentTransport.AGY:
        run_id = (opts.extra_env or {}).get(str(MCP_RUN_ID_ENV)) or str(uuid4())
        if opts.workspace_path is not None:
            _clear_session_completion_sentinel(opts.workspace_path, run_id)
        return (
            yield from run_pty_and_read_lines(
                cmd,
                ctx,
                PtyExtras(expected_session_id=run_id),
            )
        )
    return (yield from run_pty_and_read_lines(cmd, ctx, PtyExtras()))


_DETACHED_LEAK_SCAN_INTERVAL_S = 30.0
_detached_leak_scans: deque[tuple[str, float]] = deque(maxlen=64)


def _settle_attempt_leftovers(
    workspace_path: Path | None,
    census: TempRootCensus,
    transcript: str,
    scope_id: str | None,
) -> None:
    claimed = settle_attempt_scratch(workspace_path, census, transcript)
    if workspace_path is None:
        return
    key = str(workspace_path)
    now = time.time()
    previous_scan = next((at for root, at in reversed(_detached_leak_scans) if root == key), None)
    if previous_scan is not None and now - previous_scan < _DETACHED_LEAK_SCAN_INTERVAL_S:
        return
    window_start = (
        census.started_at if previous_scan is None else min(census.started_at, previous_scan)
    )
    _detached_leak_scans.append((key, now))
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        reap_detached_leaks_in(
            (workspace_path, *claimed), started_after=window_start, scope_id=scope_id
        )


def _enter_private_agent_tmpdir() -> tuple[AbstractContextManager[Path], str]:
    scope = private_agent_tmpdir()
    return scope, str(scope.__enter__())


def _agent_runtime_env(
    agent_env: dict[str, str] | None,
    scope_env: dict[str, str],
    agent_tmp: str,
    options: InvokeOptions,
) -> dict[str, str]:
    return {
        **(agent_env or {}),
        **scope_env,
        **contained_run_env(agent_tmp),
        **scratch_env(options.workspace_path),
        **session_limit_env(options.max_session_seconds),
    }


def _mark_attempt_start(
    config: AgentConfig, workspace_path: Path | None, agent_env: dict[str, str] | None
) -> None:
    mark_raw_transcript_attempt_start(workspace_path, config)
    run_id = (agent_env or {}).get(str(MCP_RUN_ID_ENV))
    if workspace_path is not None and run_id:
        clear_refused_declaration(workspace_path, run_id)


def invoke_agent(
    config: AgentConfig,
    prompt_file: str,
    *,
    options: InvokeOptions | None = None,
    _clock: Clock | None = None,
) -> Generator[str, None, AttemptEnded | None]:
    base_opts = options or InvokeOptions()
    _fail_for_missing_credentials(config, base_opts, env_getter=agent_environment_value)
    _fail_for_unsupported_local_opencode_model(config, base_opts)
    runtime = resolve_invocation_runtime(
        config,
        base_opts.extra_env,
        base_opts.workspace_path,
        master_prompt_file=base_opts.master_prompt_file,
        unsafe_mode=base_opts.unsafe_mode,
    )
    _mark_attempt_start(config, base_opts.workspace_path, runtime.agent_env)
    scratch_census = TempRootCensus.take()
    monitor: WorkspaceMonitor | None = None
    process_scope = reaped_process_scope("agent", owner_pid=os.getpid())
    scope_env = process_scope.__enter__()
    agent_tmp_scope, agent_tmp = _enter_private_agent_tmpdir()
    try:
        runtime_env = _agent_runtime_env(runtime.agent_env, scope_env, agent_tmp, base_opts)
        if _agent_transport(config) == AgentTransport.CURSOR:
            cursor_config_home = Path(runtime_env["XDG_CONFIG_HOME"]) if runtime_env else None
            cursor_home = Path(runtime_env["HOME"]) if runtime_env else None
            has_cursor_auth = _has_cursor_file_credentials(cursor_config_home, cursor_home)
            if not (runtime_env and runtime_env.get("CURSOR_API_KEY")) and not has_cursor_auth:
                raise MissingCredentialsError(
                    config.cmd.split()[0],
                    "CURSOR_API_KEY not set and no unexpired Cursor login projected ("
                    + (runtime.credential_refusal or "no Cursor login was found")
                    + "): Ralph reads auth.json, the macOS keychain and the Cursor IDE; "
                    "run 'agent login' or set CURSOR_API_KEY",
                )
        opts = _prepare_interactive_claude_options(base_opts, config)
        mcp_endpoint = runtime.mcp_endpoint
        allowed_mcp_tool_names = provider_allowed_mcp_tool_names(config, mcp_endpoint)
        cmd = _build_command(
            config,
            prompt_file,
            options=_BuildCommandOptions(
                model_flag=opts.model_flag,
                session_id=opts.session_id,
                resume_note=opts.resume_note,
                verbose=opts.verbose,
                mcp_endpoint=mcp_endpoint,
                allowed_mcp_tool_names=allowed_mcp_tool_names,
                unsafe_mode=opts.unsafe_mode,
                master_prompt_file=opts.master_prompt_file,
                workspace_path=opts.workspace_path,
                initial_session_id=opts.initial_session_id,
                settings_json=opts.settings_json,
                stop_sentinel_path=opts.stop_sentinel_path,
                pi_mcp_extension_path=runtime_env.get(PI_MCP_EXTENSION_ENV)
                if runtime_env is not None
                else None,
            ),
        )
        logger.info("Invoking agent: {}", _command_for_log(config, cmd, prompt_file))

        label_scope = None
        if runtime_env is not None:
            label_scope = runtime_env.get(str(AGENT_LABEL_SCOPE_ENV))
        registry = _make_child_registry(opts)
        transport_for_registry = _agent_transport(config)
        if opts.subagent_pid_registry is not None and opts.subagent_pid_source is not None:
            subagent_pid_source = opts.subagent_pid_source
            _subagent_pid_registry = opts.subagent_pid_registry
        else:
            (
                _subagent_pid_registry,
                subagent_pid_source,
            ) = (
                _registry_module()
                .AgentRegistry()
                .build_subagent_pid_registry(transport_for_registry)
            )
        execution_strategy = _watch_own_sessions(
            strategy_for_command(
                config.cmd,
                transport_for_registry,
                label_scope=label_scope,
                registry=registry,
                subagent_pid_source=subagent_pid_source,
            ),
            runtime.codex_home,
        )
        liveness_probe = DefaultLivenessProbe(registry=registry)
        monitor = _start_workspace_monitor(
            opts.workspace_path,
            classifier=WorkspaceChangeClassifier(
                weights=_normalize_workspace_change_weights(opts.workspace_change_weights)
            )
            if opts.workspace_path is not None
            else None,
            factory=opts.workspace_monitor_factory,
        )
        policy = _policy_from_options(opts)

        ctx = AgentRunCtx(
            config=config,
            show_progress=opts.show_progress,
            extra_env=runtime_env,
            workspace_path=opts.workspace_path,
            policy=policy,
            execution_strategy=execution_strategy,
            liveness_probe=liveness_probe,
            process_teardown=opts.process_teardown,
            waiting_listener=opts.waiting_listener,
            pre_output_listener=opts.pre_output_listener,
            monitor=monitor,
            required_artifact=opts.required_artifact,
            requires_completion_evidence=opts.requires_completion_evidence,
            clock=_clock,
            evaluate_completion_fn=evaluate_completion,
            connectivity_state_provider=opts.connectivity_state_provider,
            is_waiting_state_provider=opts.is_waiting_state_provider,
            input_prompt=DEFAULT_FILE_BACKEND.read_text(Path(prompt_file), encoding="utf-8"),
            relay_activity_sink_register=opts.relay_activity_sink_register,
            relay_health_error=opts.relay_health_error,
            workspace_probe=opts.workspace_probe,
            workspace=opts.workspace,
            phase=opts.phase,
            changes_the_project=opts.changes_the_project,
            agy_cli_log_path=private_agy_cli_log_path(runtime_env, mcp_endpoint),
        )
        ctx = replace(ctx, expected_session_id=opts.session_id)

        transport = _agent_transport(config)
        requires_pty = _transport_requires_pty(config, transport)

        probe, probe_workspace, probe_phase = _observe_probe_before(opts)
        try:
            with running_agent_status(
                opts.phase, opts.agent_name or config.display_name or config.cmd.split()[0]
            ):
                if requires_pty:
                    attempt_ended = yield from _run_pty_execution(
                        cmd, ctx, opts, transport, prompt_file
                    )
                else:
                    attempt_ended = yield from run_subprocess_and_read_lines(cmd, ctx)
        except BaseException as exc:
            _capture_failure_observation(probe, probe_workspace, probe_phase, opts, exc)
            raise

        _log_workspace_completion(monitor)
        return attempt_ended
    finally:
        if runtime.cleanup is not None:
            runtime.cleanup()
        _stop_workspace_monitor(monitor)
        process_scope.__exit__(None, None, None)
        agent_tmp_scope.__exit__(None, None, None)
        _settle_attempt_leftovers(
            base_opts.workspace_path,
            scratch_census,
            raw_transcript_attempt_text(base_opts.workspace_path, config),
            scope_env.get(PROCESS_SCOPE_ENV),
        )


def _fail_for_missing_credentials(
    config: AgentConfig,
    options: InvokeOptions,
    env_getter: Callable[[str], str | None] | None = None,
) -> None:
    transport = _agent_transport(config)
    required_env_var: str | None = None
    if transport in {AgentTransport.CLAUDE, AgentTransport.CLAUDE_INTERACTIVE}:
        if config.cmd.split()[:1] in (["ccs"], ["claude"]):
            return
        required_env_var = "ANTHROPIC_API_KEY"
    elif transport == AgentTransport.OPENCODE:
        model_id = opencode_model_id_from_flag(options.model_flag or config.model_flag)
        provider = model_id.split("/", maxsplit=1)[0] if model_id is not None else ""
        required_env_var = {
            "anthropic": "ANTHROPIC_API_KEY",
            "openai": "OPENAI_API_KEY",
        }.get(provider)
    elif transport == AgentTransport.CURSOR:
        return
    if required_env_var is None:
        return
    extra_env = options.extra_env or {}
    if extra_env.get(required_env_var):
        return
    getter = env_getter if env_getter is not None else os.environ.get
    if getter(required_env_var):
        return
    raise MissingCredentialsError(config.cmd.split()[0], f"{required_env_var} not set")


def _fail_for_unsupported_local_opencode_model(
    config: AgentConfig,
    options: InvokeOptions,
    env_getter: Callable[[str], str | None] | None = None,
) -> None:
    if _agent_transport(config) != AgentTransport.OPENCODE:
        return
    model_id = opencode_model_id_from_flag(options.model_flag or config.model_flag)
    if model_id is None:
        return

    if opencode_binary_override(env_getter):
        return
    command_name = config.cmd.split()[0]
    message = validate_local_model_support(model_id, command=command_name)
    if message is None:
        return
    raise AgentInvocationError("opencode", 1, message)


def resolve_invocation_runtime(
    config: AgentConfig,
    extra_env: dict[str, str] | None,
    workspace_path: Path | None,
    *,
    _base_env: Mapping[str, str] | None = None,
    master_prompt_file: str | None = None,
    unsafe_mode: bool = False,
) -> ResolvedInvocationRuntime:
    resolver_cls = RUNTIME_RESOLVERS[_agent_transport(config)]
    return resolver_cls().resolve(
        config,
        extra_env,
        workspace_path,
        base_env=_base_env,
        master_prompt_file=master_prompt_file,
        unsafe_mode=unsafe_mode,
    )


def _provider_allowed_mcp_tool_names(
    config: AgentConfig,
    endpoint: str | None,
) -> tuple[str, ...]:
    if endpoint is None or _agent_transport(config) not in (
        AgentTransport.CLAUDE,
        AgentTransport.CLAUDE_INTERACTIVE,
    ):
        return ()
    command_parts = config.cmd.split()
    agent_name = command_parts[0] if command_parts else "claude"
    try:
        canonical_names = _canonical_http_mcp_tool_names(endpoint)
    except (PreflightError, ValueError) as exc:
        message = (
            "Refusing to launch: Ralph could not discover its MCP tools at "
            f"{endpoint}, so Claude's native-tool restriction cannot be built "
            f"({exc}). Launching anyway would strip the operator's own MCP "
            "servers (--strict-mcp-config) while leaving every native Claude "
            "tool enabled, which is the opposite of the intended posture and "
            "contradicts the prompt Ralph sends. Retry once the Ralph MCP "
            "server is reachable."
        )
        logger.error(message)
        raise AgentInvocationError(agent_name, 1, message) from exc
    return tuple(claude_tool_name(tool_name) for tool_name in canonical_names)


def _canonical_http_mcp_tool_names(endpoint: str) -> tuple[str, ...]:
    return canonicalize_tool_names(discover_http_mcp_tool_names(endpoint))


def _discover_http_mcp_tool_names(endpoint: str) -> list[str]:
    target = parse_http_endpoint(endpoint)
    initialize_response, session_id = post_http_jsonrpc_with_session(
        endpoint,
        target,
        initialize_request(),
    )
    ensure_no_preflight_error("HTTP MCP initialize", initialize_response.get("error"))
    initialized_response, session_id = post_http_jsonrpc_with_session(
        endpoint,
        target,
        initialized_notification(),
        session_id=session_id,
    )
    ensure_no_preflight_error(
        "HTTP MCP notifications/initialized", initialized_response.get("error")
    )
    tools_response, _ = post_http_jsonrpc_with_session(
        endpoint,
        target,
        tools_list_request(),
        session_id=session_id,
    )
    ensure_no_preflight_error("HTTP MCP tools/list", tools_response.get("error"))
    return extract_preflight_tool_names(tools_response.get("result"), "HTTP MCP")


discover_http_mcp_tool_names = _discover_http_mcp_tool_names


bounded_output_lines = _bounded_output_lines
run_pty_and_read_lines = _run_pty_and_read_lines_impl
run_subprocess_and_read_lines = _run_subprocess_and_read_lines
pending_vt_snapshot_line = _pending_vt_snapshot_line
extract_choice_menu_state = _extract_choice_menu_state
plan_choice_menu_response = _plan_choice_menu_response
permission_prompt_action_message = _permission_prompt_action_message
is_permission_prompt_line = _is_permission_prompt_line
interactive_auto_response_for_prompt = _interactive_auto_response_for_prompt
build_command = _build_command
BuildCommandOptions = _BuildCommandOptions
command_for_log = _command_for_log
provider_allowed_mcp_tool_names = _provider_allowed_mcp_tool_names
discover_http_mcp_tool_names = _discover_http_mcp_tool_names
IdleStreamTimeoutError = _IdleStreamTimeoutError
read_lines_from_process = _read_lines_from_process
raise_on_relay_health_error = _raise_on_relay_health_error
policy_from_options = _policy_from_options
merge_mcp_toml_into_upstreams = _merge_mcp_toml_into_upstreams


def wait_for_descendants_then_recheck(
    handle: ManagedProcess | ManagedPtyProcess,
    agent_name_or_opts: str | CompletionCheckOptions,
    opts_or_parsed_output: CompletionCheckOptions | list[str],
    parsed_output: list[str] | None = None,
    *,
    clock: Clock | None = None,
    teardown: ProcessTeardown | None = None,
) -> AgentExecutionState:
    return _wait_for_descendants_then_recheck(
        handle,
        agent_name_or_opts,
        opts_or_parsed_output,
        parsed_output,
        clock=clock,
        supervisor=AttemptSupervisor.for_recorder(None, handle, process_teardown=teardown),
    )


__all__ = [
    "TURN_BOUNDARY_MARKER",
    "AgentInactivityTimeoutError",
    "AgentInvocationError",
    "AgentRunCtx",
    "AgyIncompleteExitError",
    "AttemptEnded",
    "BoundedLinesQueue",
    "BrokenAgentExitError",
    "BuildCommandOptions",
    "CompletionCheckOptions",
    "IdleStreamTimeoutError",
    "InactivityTimeoutOpts",
    "InteractivePermissionPromptError",
    "InvokeOptions",
    "InvokeRuntimeOptions",
    "MissingCredentialsError",
    "OpenCodeResumableExitError",
    "PiContextExhaustedExitError",
    "PiProviderFailureExitError",
    "ProcessLineReader",
    "ProcessReaderCtx",
    "PtyExtras",
    "PtyLineReader",
    "QuotaExhaustedError",
    "ResolvedInvocationRuntime",
    "SupervisionInfrastructureError",
    "TerminationRecorder",
    "UnsupportedMcpTransportError",
    "WatchdogFireReason",
    "WorkspaceMonitor",
    "WorkspaceWatchSeams",
    "attempt_facts_for_failure",
    "bounded_output_lines",
    "broker_secret_scope",
    "build_command",
    "build_invoke_options_from_config",
    "build_nanocoder_mcp_config",
    "build_opencode_provider_config",
    "check_agent_available",
    "check_broken_agent_timer",
    "check_process_result",
    "collect_r7_diagnostic_fields",
    "command_for_log",
    "default_catalog",
    "discover_http_mcp_tool_names",
    "extract_choice_menu_state",
    "extract_transport_session_id",
    "extract_transport_session_id_from_line",
    "extract_transport_text_session_id",
    "extract_visible_tui_transport_session_id",
    "fresh_session_options",
    "get_process_manager",
    "interactive_auto_response_for_prompt",
    "invoke_agent",
    "is_canonical_session_text_line",
    "is_permission_prompt_line",
    "is_provider_quota_output_line",
    "is_quota_kill_evidence",
    "is_whole_canonical_session_line",
    "load_existing_agy_upstream_servers",
    "load_existing_claude_upstream_servers",
    "load_existing_cursor_upstream_servers",
    "load_existing_kimi_upstream_servers",
    "load_existing_nanocoder_upstream_servers",
    "parent_broker_secret",
    "pending_vt_snapshot_line",
    "permission_prompt_action_message",
    "plan_choice_menu_response",
    "policy_from_options",
    "prepare_codex_home_with_upstreams",
    "provider_allowed_mcp_tool_names",
    "provider_quota_kill_evidence",
    "provider_quota_line_evidence",
    "provider_quota_line_matches",
    "raise_if_quota_exhausted",
    "raise_on_relay_health_error",
    "read_lines_from_process",
    "recovery_action_for_failure_reason",
    "resolve_invocation_runtime",
    "resolve_resume_session_id",
    "run_pty_and_read_lines",
    "run_subprocess_and_read_lines",
    "shutil",
    "starts_with_canonical_session_marker",
    "strategy_for_command",
    "subprocess",
    "termination_issuer_for_exception",
    "termination_issuer_for_fire_reason",
    "termination_issuer_for_teardown_issuer",
    "wait_for_descendants_then_recheck",
]
