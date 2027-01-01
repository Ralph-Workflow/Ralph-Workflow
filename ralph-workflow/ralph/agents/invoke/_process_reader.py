from __future__ import annotations

import contextlib
import functools
import os
import shlex
import subprocess
import sys
import threading
import traceback
from collections import deque
from pathlib import Path
from typing import IO, TYPE_CHECKING, Protocol, TypeGuard, cast, runtime_checkable

import psutil
from loguru import logger
from psutil import Error as PsutilError
from tqdm import tqdm

from ralph.agents._agy_upstream_diagnostic import agy_cli_log_start_offset
from ralph.agents._broker_secret import _BROKER_ENV_VAR_NAME, parent_broker_secret
from ralph.agents.activity import AgentActivityKind
from ralph.agents.completion_signals import completion_signals_terminal, evaluate_completion
from ralph.agents.execution_state import (
    AgentExecutionState,
    BaseExecutionStrategy,
    GenericExecutionStrategy,
    OpenCodeExecutionStrategy,
    with_prompt_echo_flag,
)
from ralph.agents.idle_watchdog import (
    ChannelName,
    CorroborationSnapshot,
    EvidenceSummary,
    IdleWatchdog,
    PostExitVerdict,
    PostExitWatchdog,
    WaitingStatusEvent,
    WaitingStatusKind,
    WatchdogFireReason,
    WatchdogVerdict,
)
from ralph.agents.idle_watchdog_kill import IdleWatchdogKilledError
from ralph.agents.invoke._bounded_lines_queue import BoundedLinesQueue
from ralph.agents.invoke._completion import (
    _MAX_STDERR_CAPTURE_BYTES,
    CompletionCheckOptions,
    _TerminationRecorder,
    _truncation_marker,
    check_process_result,
    completion_run_id_from_extra_env,
    observed_returncode,
    read_bounded_stderr,
    termination_issuer_for_fire_reason,
)
from ralph.agents.invoke._completion_termination import (
    AttemptEnded,
    publish_attempt_facts,
)
from ralph.agents.invoke._errors import (
    AgentInactivityTimeoutError,
    AgentInvocationError,
    BrokenAgentExitError,
    InactivityTimeoutOpts,
    SupervisionInfrastructureError,
    _IdleStreamTimeoutError,
)
from ralph.agents.invoke._invoke_options import report_spawn
from ralph.agents.invoke._lines_queue_helpers import _pop_queue_line
from ralph.agents.invoke._opencode_throttle import OpenCodeThrottle
from ralph.agents.invoke._pi_retry_ladder import PiRetryLadder
from ralph.agents.invoke._quota_exhausted_error import QuotaExhaustedError
from ralph.agents.invoke._session import (
    _EXPLICIT_COMPLETION_MARKER,
    _bounded_output_lines,
    extract_transport_session_id_from_line,
)
from ralph.agents.invoke._started_commands import note_started_command
from ralph.agents.invoke._tool_call_extraction import (
    extract_finished_call_seconds,
    extract_tool_result_call_id,
)
from ralph.agents.invoke._tool_call_extraction import (
    extract_tool_call_from_activity_signal as _extract_tool_call_from_activity_signal_impl,
)
from ralph.agents.invoke._tool_call_extraction import (
    extract_tool_call_id_from_activity_signal as _extract_tool_call_id_from_activity_signal_impl,
)
from ralph.agents.invoke._types import AgentRunCtx, ProcessReaderCtx
from ralph.agents.invoke.agent_search_env import apply_safe_search_env
from ralph.agents.invoke.attempt_supervision import (
    AttemptSupervisor,
    BrokenAgentTimeoutObserved,
    CompletionObserved,
    PostExitHangObserved,
    ProviderErrorObserved,
    SilenceObserved,
    StartupFailureObserved,
)
from ralph.agents.invoke.busy_descendants import (
    BusyDescendantProbe,
    alive_by_with_busy_descendants,
    alive_by_with_child_tasks,
    quiet_state_with_busy_descendants,
)
from ralph.agents.invoke.completion_quiesce import (
    CHILD_ACTIVITY_WINDOW_SECONDS,
    CompletionQuiesce,
    CompletionQuiesceDecision,
    record_partial_child_edits,
)
from ralph.agents.invoke.idle_diagnostic import as_idle_diagnostic
from ralph.agents.invoke.opencode_subagent_sessions import (
    OpenCodeSubagentSessionProbe,
    SqliteOpenCodeChildPartSource,
    default_opencode_db_path,
)
from ralph.agents.invoke.pi_subagent_runs import (
    default_pi_sessions_dir,
    pi_subagents_are_working,
)
from ralph.agents.invoke.termination_recorder import return_code_may_be_a_signal
from ralph.agents.parsers import resolve_parser_key
from ralph.agents.parsers.content_channel import ContentChannel
from ralph.agents.parsers.line_channel import line_channel, names_a_parent_tool_use
from ralph.agents.timeout_clock import Clock, SystemClock
from ralph.checked_accessors import optional_float
from ralph.config.agent_config import AgentConfig
from ralph.config.enums import AgentTransport
from ralph.display.raw_overflow import (
    get_or_create_raw_overflow_log,
    raw_log_unit_id_for,
)
from ralph.mcp.protocol.env import AGENT_LABEL_SCOPE_ENV
from ralph.mcp.server._activity_sink import (
    ActivitySink,
    reset_active_sink,
    reset_subagent_sink,
    set_active_sink,
    set_subagent_sink,
)
from ralph.process._spawn_env import scrub_activity_relay_controls
from ralph.process.child_liveness import (
    AliveBy,
    ChildLivenessRegistry,
    ChildLivenessSubagentPidSource,
    classify_child_snapshot,
)
from ralph.process.liveness import DefaultLivenessProbe, LivenessProbe
from ralph.process.manager import (
    ManagedProcess,
    ProcessEvent,
    ProcessStatus,
    SpawnOptions,
    get_process_manager,
)
from ralph.recovery.attempt_facts import TerminationIssuer
from ralph.runtime_events import current_runtime_event
from ralph.text_size import utf8_size
from ralph.timeout_defaults import (
    BROKEN_AGENT_EXIT_SETTLE_SECONDS,
    BROKEN_AGENT_OUTPUT_GRACE_SECONDS,
)

from ._implicit_completion import exit_zero_needs_no_evidence
from ._monitor_factory import _make_process_monitor
from ._quota_detection import (
    agy_log_quota_refusal,
    is_quota_kill_evidence,
    provider_quota_line_evidence,
)

_CURSOR_SSH_MARKERS = ("SSH_CLIENT", "SSH_TTY", "SSH_CONNECTION")

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator, Sequence
    from contextvars import Token

    from ralph.agents.activity import AgentActivitySignal
    from ralph.agents.idle_watchdog._workspace_change_kind import WorkspaceChangeKind
    from ralph.mcp.server._activity_sink import ActivitySink
    from ralph.process.manager import ManagedPtyProcess
    from ralph.process.monitor import ProcessMonitor
    from ralph.process.teardown import ProcessTeardown

_MAX_PARSED_OUTPUT_LINES = 256
_NON_MEANINGFUL_ACTIVITY_KINDS: frozenset[AgentActivityKind] = frozenset(
    {
        AgentActivityKind.LIFECYCLE,
        AgentActivityKind.ERROR_LINE,
        AgentActivityKind.PROGRESS_REPORT,
    }
)
_TERMINAL_PROCESS_STATUSES: frozenset[ProcessStatus] = frozenset(
    {ProcessStatus.EXITED, ProcessStatus.KILLED, ProcessStatus.FAILED}
)


@runtime_checkable
class _EvidenceSummaryWatchdog(Protocol):
    @property
    def clock(self) -> Clock: ...

    def last_evidence_summary(self, now: float | None = None) -> EvidenceSummary: ...


def _subagent_activity_observed(watchdog: _EvidenceSummaryWatchdog) -> bool | None:
    try:
        channel = watchdog.last_evidence_summary(watchdog.clock.monotonic()).by_name(
            ChannelName.SUBAGENT_LIVENESS
        )
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError):
        return None
    if channel is None:
        return None
    counter = cast("int | None", getattr(channel, "counter", None))
    if counter is None:
        return False
    return counter > 0


def _record_parser_subagent_activity(
    parser_key: str,
    watchdog: IdleWatchdog,
    queued_line: str,
) -> None:
    if line_channel(parser_key, queued_line) is ContentChannel.SUBAGENT or names_a_parent_tool_use(
        queued_line
    ):
        watchdog.record_subagent_work(description=queued_line)


def _is_idle_watchdog(value: object) -> TypeGuard[IdleWatchdog]:
    summary: object = getattr(value, "last_evidence_summary", None)
    clock: object = getattr(value, "clock", None)
    return callable(summary) and clock is not None


def _watchdog_elapsed_seconds(watchdog: object) -> float | None:
    raw: object = getattr(watchdog, "invocation_elapsed_seconds", None)
    if raw is None:
        return None
    elapsed = optional_float(raw)
    if elapsed is None:
        raise TypeError(f"expected numeric watchdog elapsed seconds, got {type(raw).__name__}")
    return elapsed


def _termination_recorder_of(reader: object) -> _TerminationRecorder | None:
    raw: object = getattr(reader, "termination_recorder", None)
    if raw is None:
        return None
    if not isinstance(raw, _TerminationRecorder):
        raise TypeError(f"expected a termination recorder, got {type(raw).__name__}")
    return raw


def _record_watchdog_evidence(recorder: _TerminationRecorder, watchdog: object) -> None:
    elapsed = _watchdog_elapsed_seconds(watchdog)
    recorder.record_elapsed_to_terminal(int(elapsed * 1000) if elapsed is not None else None)
    if _is_idle_watchdog(watchdog):
        recorder.record_subagent_activity(observed=_subagent_activity_observed(watchdog))


def _reclassify_supervisor_idle_fire(
    fire_reason: WatchdogFireReason,
    handle: object,
    recorder: _TerminationRecorder,
    *,
    completion_gated: bool,
) -> WatchdogFireReason:
    if not completion_gated:
        return fire_reason
    if not isinstance(handle, ManagedProcess):
        return fire_reason
    if termination_issuer_for_fire_reason(fire_reason) is not TerminationIssuer.SUPERVISOR_IDLE:
        return fire_reason
    exited_returncode = observed_returncode(handle)
    if exited_returncode is None or return_code_may_be_a_signal(exited_returncode):
        return fire_reason
    if not _has_live_session_orphan(handle):
        return fire_reason
    recorder.record_observed_returncode(exited_returncode)
    recorder.record_reported_returncode(exited_returncode)
    return WatchdogFireReason.DESCENDANT_HANG


def _has_live_session_orphan(handle: ManagedProcess) -> bool:
    try:
        process_group = handle.record.pgid
        for proc in psutil.process_iter(["pgid", "status"]):
            info: dict[str, object] = dict(proc.info)
            if info.get("pgid") != process_group or proc.pid == handle.pid:
                continue
            if info.get("status") != "zombie":
                return True
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError, PsutilError):
        return False
    return False


def _attach_fire_attempt_facts(
    exc: _IdleStreamTimeoutError,
    converted: AgentInactivityTimeoutError,
    handle: ManagedProcess,
    recorder: _TerminationRecorder,
) -> None:
    exited_returncode = observed_returncode(handle)
    if (
        termination_issuer_for_fire_reason(exc.reason) is TerminationIssuer.POST_EXIT_WATCHDOG
        and exited_returncode is not None
        and not return_code_may_be_a_signal(exited_returncode)
    ):
        converted.returncode = exited_returncode
    publish_attempt_facts(converted, recorder)


def _observe_attempt_event(reader: object, activity_signal: AgentActivitySignal) -> None:
    recorder = _termination_recorder_of(reader)
    if recorder is None:
        return
    tool_name: str | None = None
    if activity_signal.kind == AgentActivityKind.TOOL_USE:
        tool_call = _extract_tool_call_from_activity_signal(activity_signal.raw)
        tool_name = tool_call[0] if tool_call is not None else None
    recorder.observe_event(str(activity_signal.kind), tool_name)


def _agent_command_name(config: AgentConfig) -> str:
    return shlex.split(config.cmd)[0]


@runtime_checkable
class _PromptSink(Protocol):
    def write(self, data: str) -> int: ...
    def flush(self) -> None: ...
    def close(self) -> None: ...


@runtime_checkable
class _WritableTextStream(Protocol):
    def fileno(self) -> int: ...
    def write(self, data: str) -> int: ...
    def flush(self) -> None: ...
    def close(self) -> None: ...
    @property
    def encoding(self) -> str | None: ...
    @property
    def errors(self) -> str | None: ...


@runtime_checkable
class _LineIterableStream(Protocol):
    def __iter__(self) -> Iterator[str]: ...


def _is_nullary_callable(value: object) -> TypeGuard[Callable[[], object]]:
    return callable(value)


def _deliver_prompt_on_stdin(handle: ManagedProcess, prompt: str) -> None:
    stream_obj: object = handle.stdin
    if stream_obj is None:
        return
    if not isinstance(stream_obj, _WritableTextStream):
        if isinstance(stream_obj, _PromptSink):
            _write_prompt_to_stream(stream_obj, prompt)
        return
    text_stream = stream_obj
    try:
        write_fd = os.dup(text_stream.fileno())
    except (AttributeError, OSError, ValueError):
        _write_prompt_to_stream(text_stream, prompt)
        return
    payload = prompt.encode(text_stream.encoding or "utf-8", text_stream.errors or "strict")
    with contextlib.suppress(OSError, ValueError):
        text_stream.close()
    threading.Thread(
        target=functools.partial(_write_prompt_to_fd, write_fd, payload),
        name="ralph-stdin-prompt",
        daemon=True,
    ).start()


def _write_prompt_to_fd(fd: int, payload: bytes) -> None:
    view = memoryview(payload)
    try:
        while view:
            written = os.write(fd, view)
            view = view[written:]
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


def _write_prompt_to_stream(stream: _PromptSink, prompt: str) -> None:
    try:
        stream.write(prompt)
        stream.flush()
    except (OSError, ValueError):
        pass
    finally:
        with contextlib.suppress(OSError, ValueError):
            stream.close()


def split_prompt_for_stdin_delivery(
    command: Sequence[str],
    config: AgentConfig,
) -> tuple[list[str], str | None]:
    if not command:
        return [], None
    if config.transport is AgentTransport.OPENCODE:
        return list(command[:-1]), command[-1]
    if config.transport is AgentTransport.CODEX:
        return [*command[:-1], "-"], command[-1]
    return list(command), None


def _effective_broken_agent_grace_seconds(watchdog: IdleWatchdog) -> float:
    configured = watchdog.no_output_at_start_seconds
    if configured is None:
        return BROKEN_AGENT_OUTPUT_GRACE_SECONDS
    return max(BROKEN_AGENT_OUTPUT_GRACE_SECONDS, configured - 3.0)


def _effective_exit_settle_seconds(watchdog: IdleWatchdog) -> float:
    configured = watchdog.drain_window_seconds
    return min(
        max(BROKEN_AGENT_EXIT_SETTLE_SECONDS, configured),
        BROKEN_AGENT_OUTPUT_GRACE_SECONDS,
    )


def _exit_evidence_has_settled(watchdog: IdleWatchdog) -> bool:
    settled_for = watchdog.seconds_since_process_exit
    return settled_for is not None and settled_for >= _effective_exit_settle_seconds(watchdog)


def _record_broken_agent_termination(
    recorder: _TerminationRecorder | None,
    watchdog: IdleWatchdog,
    returncode: int | None,
) -> None:
    if recorder is None:
        return
    recorder.record_issuer(TerminationIssuer.SUPERVISOR_IDLE)
    recorder.record_liveness(observed=True)
    recorder.record_observed_returncode(returncode)
    _record_watchdog_evidence(recorder, watchdog)


def _resolve_attempt_supervisor(
    supervisor: AttemptSupervisor | None,
    termination_recorder: _TerminationRecorder | None,
    handle: ManagedProcess | ManagedPtyProcess,
    process_teardown: ProcessTeardown | None,
) -> AttemptSupervisor:
    if supervisor is not None:
        return supervisor
    return AttemptSupervisor.for_recorder(
        termination_recorder, handle, process_teardown=process_teardown
    )


def check_broken_agent_timer(
    handle: ManagedProcess | ManagedPtyProcess,
    watchdog: IdleWatchdog,
    agent_name: str,
    process_teardown: ProcessTeardown | None = None,
    *,
    termination_recorder: _TerminationRecorder | None = None,
    supervisor: AttemptSupervisor | None = None,
    execution_strategy: BaseExecutionStrategy | None = None,
) -> None:
    if watchdog._config.profile.value == "activity_only":
        return
    grace_seconds = _effective_broken_agent_grace_seconds(watchdog)
    elapsed_seconds = watchdog.invocation_elapsed_seconds
    liveness_observed = True
    try:
        process_alive = handle.poll() is None
    except (OSError, RuntimeError, ValueError, AttributeError):
        process_alive = True
        liveness_observed = False
    watchdog.record_process_liveness(is_alive=process_alive, observed=liveness_observed)
    evidence = watchdog.circumstantial_evidence()
    if (
        elapsed_seconds > 0.0
        and not evidence.process_alive
        and _exit_evidence_has_settled(watchdog)
        and not evidence.has_meaningful_output
        and not evidence.has_session_id_captured
        and watchdog.observed_output_is_structurally_small()
    ):
        attempt = _resolve_attempt_supervisor(
            supervisor, termination_recorder, handle, process_teardown
        )
        if attempt.winner is not None:
            return
        returncode = handle.poll()
        _record_broken_agent_termination(termination_recorder, watchdog, returncode)
        error = BrokenAgentExitError(
            agent_name,
            reason="no_output",
            elapsed_seconds=elapsed_seconds,
            grace_seconds=grace_seconds,
            returncode=0 if returncode is None else int(returncode),
            stderr=read_bounded_stderr(handle),
        )
        if termination_recorder is not None:
            publish_attempt_facts(error, termination_recorder)
        raise error
    if (
        elapsed_seconds < max(BROKEN_AGENT_OUTPUT_GRACE_SECONDS, grace_seconds)
        or evidence.has_meaningful_output
        or (execution_strategy is not None and execution_strategy.provider_is_answering())
    ):
        return
    if not watchdog.observed_output_is_structurally_small():
        return
    has_output = watchdog.has_any_output()
    attempt = _resolve_attempt_supervisor(
        supervisor, termination_recorder, handle, process_teardown
    )
    outcome = attempt.act(BrokenAgentTimeoutObserved(has_output))
    if outcome is None:
        return
    _record_watchdog_evidence(attempt.recorder, watchdog)
    error = BrokenAgentExitError(
        agent_name,
        reason="no_llm_activity" if has_output else "no_output",
        elapsed_seconds=elapsed_seconds,
        grace_seconds=grace_seconds,
        provider_answered=(
            execution_strategy is not None and execution_strategy.provider_has_answered()
        ),
    )
    if termination_recorder is not None:
        publish_attempt_facts(error, attempt.recorder)
    raise error


def make_line_reader(
    handle: ManagedProcess,
    ctx: ProcessReaderCtx,
    clock: Clock,
) -> ProcessLineReader:
    return ProcessLineReader(handle, ctx, clock)


def record_line_activity(
    reader: ProcessLineReader,
    watchdog: IdleWatchdog,
    queued_line: str,
) -> None:
    reader._record_line_activity(watchdog, queued_line)


_RESUMABLE_FIRE_REASONS: frozenset[WatchdogFireReason] = frozenset(
    {
        WatchdogFireReason.NO_OUTPUT_AT_START,
        WatchdogFireReason.NO_OUTPUT_DEADLINE,
        WatchdogFireReason.NO_PROGRESS_QUIET,
        WatchdogFireReason.STALLED_AFTER_TOOL_RESULT,
        WatchdogFireReason.REPEATED_ERROR_LOOP,
        WatchdogFireReason.REPEATED_IDENTICAL_TOOL_CALL,
    }
)


def _is_resumable_fire_reason(reason: WatchdogFireReason) -> bool:
    return reason in _RESUMABLE_FIRE_REASONS


def _raise_on_relay_health_error(reader: object, agent_name: str) -> None:
    raw_provider: object = getattr(reader, "_relay_health_error", None)
    if not callable(raw_provider):
        return
    provider = cast("Callable[[], str | None]", raw_provider)
    detail = provider()
    if isinstance(detail, str) and detail:
        raise SupervisionInfrastructureError(agent_name, detail)


def _convert_idle_stream_timeout_to_agent_error(
    agent_name: str,
    exc: _IdleStreamTimeoutError,
    parsed_output: tuple[str, ...] | list[str],
    *,
    explicit_completion_seen: bool = False,
    captured_session_id: str | None = None,
    expected_session_id: str | None = None,
) -> AgentInactivityTimeoutError:
    session_resume_safe = _is_resumable_fire_reason(exc.reason)
    return AgentInactivityTimeoutError(
        agent_name,
        exc.timeout_seconds,
        _bounded_output_lines(
            tuple(parsed_output),
            explicit_completion_seen=explicit_completion_seen,
        ),
        InactivityTimeoutOpts(
            reason=exc.reason,
            session_resume_safe=session_resume_safe,
            resumable_session_id=captured_session_id or expected_session_id,
            diagnostic=(
                as_idle_diagnostic(dict(exc.diagnostic)) if exc.diagnostic is not None else None
            ),
            runtime_event=(
                exc.__cause__.runtime_event
                if isinstance(exc.__cause__, IdleWatchdogKilledError)
                else None
            ),
        ),
    )


def _subprocess_env(extra_env: dict[str, str] | None) -> dict[str, str]:
    env = scrub_activity_relay_controls(os.environ.copy())
    env.pop(_BROKER_ENV_VAR_NAME, None)
    if extra_env:
        env.update(extra_env)
    if extra_env and "AGENT_CLI_CREDENTIAL_STORE" in extra_env:
        for marker in _CURSOR_SSH_MARKERS:
            env.pop(marker, None)
    env.pop(_BROKER_ENV_VAR_NAME, None)
    scrub_activity_relay_controls(env)
    apply_safe_search_env(env)
    return env


def _extract_tool_call_from_activity_signal(
    raw: str,
) -> tuple[str, dict[str, object] | None] | None:
    return _extract_tool_call_from_activity_signal_impl(raw)


def _extract_tool_call_id_from_activity_signal(raw: str) -> str | None:
    return _extract_tool_call_id_from_activity_signal_impl(raw)


class ProcessLineReader:
    __slots__ = (
        "__weakref__",
        "_agy_cli_log",
        "_busy_descendants",
        "_captured_session_id",
        "_changes_the_project",
        "_clock",
        "_completion_is_terminal",
        "_completion_quiesce",
        "_config",
        "_connectivity_state_provider",
        "_cpu_baselines",
        "_exit_zero_needs_no_evidence",
        "_expected_session_id",
        "_handle",
        "_input_prompt",
        "_is_waiting_state_provider",
        "_last_activity_kind",
        "_last_activity_meaningful",
        "_last_hard_stop",
        "_lines_event",
        "_lines_lock",
        "_lines_queue",
        "_log_growth_state",
        "_monitor",
        "_opencode_child_part_source",
        "_opencode_subagent_probe",
        "_opencode_throttle",
        "_parser_key",
        "_pi_retry_ladder",
        "_pi_sessions_dir",
        "_policy",
        "_pre_output_listener",
        "_probe",
        "_process_monitor",
        "_process_teardown",
        "_quota_error",
        "_raw_overflow",
        "_reader_done",
        "_reader_finished",
        "_refusal_lock",
        "_relay_activity_sink_register",
        "_relay_health_error",
        "_remove_relay_sink",
        "_stderr_capture",
        "_stderr_capture_truncated",
        "_stderr_lock",
        "_strategy",
        "_supervisor",
        "_terminal_counter",
        "_unsubscribe",
        "_waiting_listener",
        "_watchdog",
        "_workspace_path",
    )

    def __init__(
        self,
        handle: ManagedProcess,
        ctx: ProcessReaderCtx,
        clock: Clock,
        *,
        agy_cli_log: tuple[Path, int] | None = None,
        supervisor: AttemptSupervisor | None = None,
    ) -> None:
        self._handle = handle
        self._supervisor = supervisor
        self._config = ctx.config
        transport = ctx.config.transport or AgentTransport.GENERIC
        self._parser_key = resolve_parser_key(
            ctx.config.cmd,
            ctx.config.json_parser,
            transport,
        )
        self._policy = ctx.policy
        self._strategy = ctx.execution_strategy or GenericExecutionStrategy()
        self._probe = ctx.liveness_probe or DefaultLivenessProbe()
        self._process_teardown = ctx.process_teardown
        self._waiting_listener = ctx.waiting_listener
        self._pre_output_listener = ctx.pre_output_listener
        self._monitor = ctx.monitor
        self._connectivity_state_provider = ctx.connectivity_state_provider
        self._is_waiting_state_provider = ctx.is_waiting_state_provider
        self._completion_is_terminal = ctx.completion_is_terminal
        self._exit_zero_needs_no_evidence = ctx.exit_zero_needs_no_evidence
        self._input_prompt = ctx.input_prompt
        self._expected_session_id = ctx.expected_session_id
        self._relay_activity_sink_register = ctx.relay_activity_sink_register
        self._relay_health_error = ctx.relay_health_error
        self._remove_relay_sink: Callable[[], None] | None = None
        self._clock = clock
        self._workspace_path = ctx.workspace_path
        self._changes_the_project = ctx.changes_the_project
        self._quota_error: QuotaExhaustedError | None = None
        self._refusal_lock = threading.RLock()
        self._stderr_lock = threading.Lock()
        self._stderr_capture = ""
        self._stderr_capture_truncated = False
        agy_cli_log_path = cast("Path | None", getattr(ctx, "agy_cli_log_path", None))
        self._agy_cli_log = (
            agy_cli_log
            if agy_cli_log is not None
            else (
                agy_cli_log_start_offset(agy_cli_log_path)
                if self._config.transport == AgentTransport.AGY
                else None
            )
        )
        self._lines_queue: BoundedLinesQueue = BoundedLinesQueue(maxlen=_MAX_PARSED_OUTPUT_LINES)
        self._lines_queue.set_eviction_sink(self._capture_evicted_line)
        self._lines_lock = threading.Lock()
        self._lines_event = threading.Event()
        self._terminal_counter: list[int] = [0]
        self._last_activity_meaningful: list[bool] = [False]
        self._last_hard_stop: list[WaitingStatusEvent | None] = [None]
        self._reader_done: list[bool] = [False]
        self._reader_finished = threading.Event()
        self._cpu_baselines: dict[int, tuple[float, float]] = {}
        self._busy_descendants = BusyDescendantProbe()
        self._log_growth_state: dict[str, tuple[int, float]] = {}
        self._raw_overflow = get_or_create_raw_overflow_log(
            self._workspace_path or Path.cwd(),
            raw_log_unit_id_for(self._config),
            model=self._config.model,
        )
        self._last_activity_kind = "none"
        self._captured_session_id: str | None = None
        self._opencode_child_part_source = ctx.opencode_child_part_source
        self._pi_sessions_dir = ctx.pi_sessions_dir
        self._opencode_subagent_probe: OpenCodeSubagentSessionProbe | None = None
        self._opencode_throttle = (
            OpenCodeThrottle(clock) if self._config.transport == AgentTransport.OPENCODE else None
        )
        self._pi_retry_ladder = (
            PiRetryLadder(clock) if self._config.transport == AgentTransport.PI else None
        )
        self._completion_quiesce = CompletionQuiesce(
            window_seconds=ctx.policy.descendant_wait_timeout_seconds
        )
        self._unsubscribe = get_process_manager().register_listener(self._on_process_event)

    def _on_process_event(self, event: ProcessEvent) -> None:
        if (
            event.record.label is not None
            and event.record.label.startswith("invoke:")
            and event.new_status in _TERMINAL_PROCESS_STATUSES
        ):
            self._terminal_counter[0] += 1

    def _attempt_supervisor(self) -> AttemptSupervisor:
        stored: object = getattr(self, "_supervisor", None)
        if isinstance(stored, AttemptSupervisor):
            return stored
        supervisor = AttemptSupervisor(self._handle, process_teardown=self._process_teardown)
        self._supervisor = supervisor
        return supervisor

    @property
    def termination_recorder(self) -> _TerminationRecorder:
        return self._attempt_supervisor().recorder

    def _build_subagent_pid_source(self) -> ChildLivenessSubagentPidSource | None:
        registry, prefix = self._strategy_registry_and_prefix()
        if registry is None:
            return None
        return ChildLivenessSubagentPidSource(registry, prefix)

    def _strategy_registry_and_prefix(
        self,
    ) -> tuple[ChildLivenessRegistry | None, str]:
        registry = cast(
            "ChildLivenessRegistry | None",
            getattr(self._strategy, "_registry", None),
        )
        if registry is None:
            return None, ""
        active_prefix_fn = cast(
            "Callable[[], str | None] | None",
            getattr(self._strategy, "_active_label_prefix", None),
        )
        try:
            prefix = active_prefix_fn() if active_prefix_fn is not None else ""
        except AttributeError:
            prefix = ""
        return registry, prefix or ""

    def _bind_watchdog_monitors_and_sinks(
        self, watchdog: IdleWatchdog
    ) -> tuple[Token[ActivitySink | None], Token[ActivitySink | None]]:
        if self._monitor is not None:

            def _forward_event(kind: WorkspaceChangeKind, weight: float) -> None:
                watchdog.record_workspace_event(kind=kind, weight=weight)

            self._monitor.set_on_event(_forward_event)

        def _mcp_sink(tool_name: str) -> None:
            watchdog.record_mcp_tool_call(tool_name=tool_name)

        def _subagent_sink(line: str) -> None:
            watchdog.record_subagent_work(description=line)

        sink_token = set_active_sink(_mcp_sink)
        subagent_token = set_subagent_sink(_subagent_sink)
        if self._relay_activity_sink_register is not None:
            self._remove_relay_sink = self._relay_activity_sink_register(_mcp_sink)
        return sink_token, subagent_token

    def _on_waiting_event(self, evt: WaitingStatusEvent) -> None:
        if evt.kind == WaitingStatusKind.HARD_STOP:
            self._last_hard_stop[0] = evt
        if self._waiting_listener is not None:
            self._waiting_listener(evt)

    def _probe_cpu_idle(
        self,
        *,
        scoped_active: bool | None,
        alive_by: AliveBy | None,
    ) -> bool:
        if (
            self._policy.cpu_idle_seconds is None
            or not scoped_active
            or alive_by not in (None, AliveBy.OS_DESCENDANT_ONLY_STALE_PROGRESS)
        ):
            return False
        _now = self._clock.monotonic()
        with contextlib.suppress(
            OSError, RuntimeError, ValueError, KeyError, AttributeError, PsutilError
        ):
            root_pid = self._handle.pid
            try:
                root_proc = psutil.Process(root_pid)
                child_pids = [p.pid for p in root_proc.children(recursive=True)]
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                return False
            for pid in child_pids:
                try:
                    cpu_times = psutil.Process(pid).cpu_times()
                    current_cpu = cpu_times.user + cpu_times.system
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    self._cpu_baselines.pop(pid, None)
                    continue
                if pid in self._cpu_baselines:
                    baseline_cpu, baseline_time = self._cpu_baselines[pid]
                    if current_cpu == baseline_cpu:
                        if _now - baseline_time >= self._policy.cpu_idle_seconds:
                            return True
                    else:
                        self._cpu_baselines[pid] = (current_cpu, _now)
                else:
                    self._cpu_baselines[pid] = (current_cpu, _now)
            live_pids = set(child_pids)
            for stale_pid in list(self._cpu_baselines.keys() - live_pids):
                self._cpu_baselines.pop(stale_pid, None)
        return False

    def _probe_log_growth(self, alive_by: AliveBy | None) -> bool:
        if self._policy.log_growth_seconds is None:
            return False
        _is_initial_state = bool(
            alive_by is None or alive_by == AliveBy.OS_DESCENDANT_ONLY_STALE_PROGRESS
        )
        if not _is_initial_state:
            return False
        if self._raw_overflow.is_disabled:
            return False
        _now = self._clock.monotonic()
        path_str = str(self._raw_overflow.path)
        current_size = self._raw_overflow.size_bytes
        if current_size == 0:
            return False
        if path_str in self._log_growth_state:
            baseline_size, baseline_time = self._log_growth_state[path_str]
            if current_size != baseline_size:
                self._log_growth_state[path_str] = (current_size, _now)
            elif _now - baseline_time >= self._policy.log_growth_seconds:
                return True
        else:
            self._log_growth_state[path_str] = (current_size, _now)
        return False

    def _corroborate(self) -> CorroborationSnapshot:
        ws_count: int | None = self._monitor.event_count if self._monitor is not None else None
        last_workspace_event_at: float | None = (
            self._monitor.last_event_at if self._monitor is not None else None
        )
        scoped_active: bool | None = None
        scoped_count: int | None = None
        oldest_secs_from_legacy = None
        try:
            monitor: ProcessMonitor | None = getattr(self, "_process_monitor", None)
            if monitor is not None:
                filtered_count: int = monitor.spawned_subagent_count()
                scoped_count = filtered_count
                scoped_active = filtered_count > 0
            else:
                try:
                    desc_count, desc_oldest = self._handle.descendant_snapshot()
                    scoped_count = desc_count
                    scoped_active = desc_count > 0
                    oldest_secs_from_legacy = desc_oldest
                except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
                    logger.debug(
                        "corroborator: legacy descendant_snapshot fallback failed (suppressed)"
                    )
        except (OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
            logger.debug("corroborator: process monitor count failed (suppressed)")
            scoped_count = None
            scoped_active = None
        oldest_secs: float | None = oldest_secs_from_legacy
        scoped_count_int: int | None = scoped_count
        alive_by: AliveBy | None = None
        reg = cast("ChildLivenessRegistry | None", getattr(self._strategy, "_registry", None))
        if reg is not None:
            try:
                label_prefix = cast(
                    "str | None",
                    getattr(self._strategy, "_active_label_prefix", lambda: None)(),
                )
                reg_snap = reg.snapshot(label_prefix or "")
                verdict = classify_child_snapshot(reg_snap, has_os_descendants=bool(scoped_active))
                alive_by = verdict.alive_by
            except (OSError, RuntimeError, ValueError, KeyError, AttributeError):
                logger.debug("corroborator: registry snapshot failed (suppressed)")
        elif scoped_active:
            alive_by = AliveBy.OS_DESCENDANT_ONLY_STALE_PROGRESS
        alive_by = alive_by_with_busy_descendants(alive_by, self._descendants_busy)
        alive_by = alive_by_with_child_tasks(alive_by, self._strategy.child_task_has_a_live_process)
        only_a_step_is_open = alive_by is None and self._strategy.step_is_open()

        _cpu_idle = self._probe_cpu_idle(scoped_active=scoped_active, alive_by=alive_by)
        _log_stale = self._probe_log_growth(alive_by)

        if _cpu_idle or _log_stale:
            _override: AliveBy = (
                AliveBy.LOG_STALE_WHILE_ALIVE if _log_stale else AliveBy.CPU_IDLE_WHILE_ALIVE
            )
            if alive_by in (None, AliveBy.OS_DESCENDANT_ONLY_STALE_PROGRESS):
                alive_by = _override

        return CorroborationSnapshot(
            workspace_event_count=ws_count,
            last_workspace_event_at=last_workspace_event_at,
            oldest_child_seconds=oldest_secs,
            scoped_child_active=scoped_active,
            scoped_child_count=scoped_count_int,
            terminal_child_events_total=self._terminal_counter[0],
            last_activity_was_meaningful=self._last_activity_meaningful[0],
            alive_by=alive_by,
            children_working=self._strategy.children_are_working(),
            working_child_count=self._strategy.working_child_count(),
            only_a_step_is_open=only_a_step_is_open,
            finished_answer_count=self._strategy.finished_answer_count(),
            lead_call_is_open=self._strategy.lead_call_is_open(),
            seconds_since_child_progress=self._strategy.seconds_since_child_progress(),
            child_quiet_seconds=self._strategy.child_quiet_seconds(),
        )

    def _capture_evicted_line(self, line: str) -> None:
        with contextlib.suppress(Exception):
            self._raw_overflow.append(line, counts_as_liveness=False)

    def _start_read_thread(self) -> threading.Thread:
        reader = threading.Thread(target=self._read_thread, daemon=True)
        reader.start()
        return reader

    def _start_stderr_thread(self) -> threading.Thread | None:
        stderr_pipe = cast("IO[str] | None", getattr(self._handle, "stderr", None))
        if stderr_pipe is None:
            return None
        reader = threading.Thread(target=self._read_stderr_thread, args=(stderr_pipe,), daemon=True)
        reader.start()
        return reader

    def _append_stderr(self, text: str) -> None:
        with self._stderr_lock:
            if self._stderr_capture_truncated:
                return
            available = _MAX_STDERR_CAPTURE_BYTES - len(self._stderr_capture)
            if available <= 0:
                self._stderr_capture += _truncation_marker(_MAX_STDERR_CAPTURE_BYTES)
                self._stderr_capture_truncated = True
                return
            if len(text) > available:
                self._stderr_capture += text[:available]
                self._stderr_capture += _truncation_marker(_MAX_STDERR_CAPTURE_BYTES)
                self._stderr_capture_truncated = True
                return
            self._stderr_capture += text

    def _publish_bounded_stderr(self) -> None:
        with self._stderr_lock:
            captured_stderr = self._stderr_capture
        object.__setattr__(self._handle, "_ralph_bounded_stderr", captured_stderr)

    def _quota_channel_for(self, line: str) -> ContentChannel:
        return line_channel(self._parser_key, line)

    def _read_stderr_thread(self, stderr_pipe: IO[str]) -> None:
        try:
            for line in stderr_pipe:
                if self._opencode_throttle is not None and self._opencode_throttle.consume_log_line(
                    line
                ):
                    if self._stopped_on_a_used_up_plan(self._opencode_throttle):
                        break
                    continue
                self._append_stderr(line)
                evidence = provider_quota_line_evidence(line, channel=self._quota_channel_for(line))
                if evidence is not None:
                    self._terminate_for_provider_quota(evidence.text)
                    if self._quota_error is not None:
                        break
        except (UnicodeDecodeError, ValueError):
            return
        except (OSError, RuntimeError, AttributeError, TypeError):
            logger.warning(
                "stderr reader for {cmd} stopped early: {err}",
                cmd=_agent_command_name(self._config),
                err=traceback.format_exc(limit=1).strip(),
            )
        finally:
            self._publish_bounded_stderr()

    def _finish_terminal_completion(self, *, may_wait_for_children: bool = True) -> bool:
        _raise_on_relay_health_error(self, _agent_command_name(self._config))
        if not self._result_was_delivered():
            return False
        with contextlib.suppress(Exception):
            if may_wait_for_children and self._children_still_working():
                return False
            if not may_wait_for_children:
                self._note_children_left_by_the_exit()
            self._terminate_completed_process()
            return True
        return False

    def _result_was_delivered(self) -> bool:
        if self._completion_is_terminal is None:
            return False
        with contextlib.suppress(Exception):
            return self._completion_is_terminal()
        return False

    def _children_still_working(self) -> bool:
        probe = self._opencode_subagent_probe
        if probe is None:
            return False
        active = probe.recently_active_children(within_seconds=CHILD_ACTIVITY_WINDOW_SECONDS)
        first_wait = self._completion_quiesce.deadline is None
        decision = self._completion_quiesce.decide(active, self._clock.monotonic())
        agent = _agent_command_name(self._config)
        if decision is CompletionQuiesceDecision.WAIT:
            if first_wait:
                logger.info(
                    "{} declared completion while {} child session(s) are still working ({}); "
                    "waiting up to {:.0f}s for them before teardown",
                    agent,
                    len(active),
                    ", ".join(active),
                    self._completion_quiesce.window_seconds,
                )
            return True
        if decision is CompletionQuiesceDecision.TEARDOWN_PARTIAL:
            logger.warning(
                "{} child session(s) still working {:.0f}s after {} declared completion ({}); "
                "tearing down{}",
                len(active),
                self._completion_quiesce.window_seconds,
                agent,
                ", ".join(active),
                self._what_partial_edits_lead_to(),
            )
            self._record_partial_children(active)
        return False

    def _note_children_left_by_the_exit(self) -> None:
        probe = self._opencode_subagent_probe
        if probe is None:
            return
        with contextlib.suppress(Exception):
            left = probe.unfinished_children(within_seconds=CHILD_ACTIVITY_WINDOW_SECONDS)
            if left:
                logger.warning(
                    "{} exited after declaring completion while {} child session(s) were still "
                    "working ({}){}",
                    _agent_command_name(self._config),
                    len(left),
                    ", ".join(left),
                    self._what_partial_edits_lead_to(),
                )
                self._record_partial_children(left)

    def _what_partial_edits_lead_to(self) -> str:
        return (
            "; the commit review is told the edits may be partial"
            if self._changes_the_project
            else ""
        )

    def _record_partial_children(self, children: tuple[str, ...]) -> None:
        self.termination_recorder.record_children_active_at_teardown(children)
        if self._workspace_path is not None and self._changes_the_project:
            record_partial_child_edits(
                self._workspace_path, agent=_agent_command_name(self._config), children=children
            )

    def _poll_opencode_subagent_probe(self) -> None:
        if (
            self._opencode_subagent_probe is not None
            and self._opencode_subagent_probe.poll()
            and self._opencode_throttle is not None
        ):
            self._opencode_throttle.observe_child_progress()

    def _stopped_on_a_used_up_plan(self, throttle: OpenCodeThrottle) -> bool:
        refusal = throttle.used_up_refusal()
        if refusal is None:
            return False
        self._terminate_for_provider_quota(refusal.detail, refusal.error_type)
        return self._quota_error is not None

    def _pi_subagents_are_working(self) -> bool:
        lead_session_id = self._captured_session_id or self._expected_session_id
        return lead_session_id is not None and pi_subagents_are_working(
            self._pi_sessions_dir or default_pi_sessions_dir(), lead_session_id
        )

    def _stop_when_provider_stays_throttled(self) -> None:
        if self._pi_retry_ladder is not None:
            silent_refusal = self._pi_retry_ladder.silent_refusal()
            if silent_refusal is not None:
                if self._pi_subagents_are_working():
                    self._pi_retry_ladder.observe_child_progress()
                    logger.warning(
                        "{}: the provider refused the lead session, which asks again once its "
                        "subagents finish; they are still working",
                        _agent_command_name(self._config),
                    )
                else:
                    self._terminate_for_provider_quota(silent_refusal)
        if self._opencode_throttle is None:
            return
        refusal = self._opencode_throttle.unrelieved_refusal()
        if refusal is not None:
            self._terminate_for_provider_quota(refusal.detail, refusal.error_type)

    def _final_refusal_in(self, line: str) -> str | None:
        evidence = provider_quota_line_evidence(line, channel=self._quota_channel_for(line))
        if self._pi_retry_ladder is None:
            return evidence.text if evidence is not None else None
        if evidence is not None:
            self._pi_retry_ladder.hold(evidence.text)
        return self._pi_retry_ladder.final_refusal(line)

    def _stop_if_output_ended_on_a_refusal(self) -> None:
        if self._pi_retry_ladder is None:
            return
        refusal = self._pi_retry_ladder.refusal_at_end_of_output()
        if refusal is not None:
            self._terminate_for_provider_quota(refusal)

    def _read_thread(self) -> None:
        stdout_pipe = cast("IO[str] | None", self._handle.stdout)
        if stdout_pipe is None:
            with self._lines_lock:
                self._reader_done[0] = True
            self._lines_event.set()
            self._reader_finished.set()
            return

        self._announce_pre_output_progress()
        try:
            for line in stdout_pipe:
                with self._lines_lock:
                    self._lines_queue.append(line)
                    self._lines_event.set()
                refusal = self._final_refusal_in(line)
                if refusal is not None:
                    self._terminate_for_provider_quota(refusal)
                    break
                session_id = extract_transport_session_id_from_line(line)
                if session_id is not None:
                    self._captured_session_id = session_id
                    if self._opencode_throttle is not None:
                        self._opencode_throttle.confirm_lead(session_id)
                    watchdog: IdleWatchdog | None = getattr(self, "_watchdog", None)
                    if watchdog is not None:
                        watchdog.record_session_id_capture(session_id)
            else:
                self._stop_if_output_ended_on_a_refusal()
        except UnicodeDecodeError:
            logger.warning(
                "output reader for {cmd} stopped on an undecodable byte; "
                "the transcript is truncated here: {err}",
                cmd=_agent_command_name(self._config),
                err=traceback.format_exc(limit=1).strip(),
            )
        except ValueError:
            logger.debug(
                "output reader for {cmd} stopped at stream close",
                cmd=_agent_command_name(self._config),
            )
        except (OSError, RuntimeError, AttributeError, TypeError):
            logger.warning(
                "output reader for {cmd} stopped early: {err}",
                cmd=_agent_command_name(self._config),
                err=traceback.format_exc(limit=1).strip(),
            )
        finally:
            with self._lines_lock:
                self._reader_done[0] = True
            self._lines_event.set()
            self._reader_finished.set()

    def _announce_pre_output_progress(self) -> None:
        if self._pre_output_listener is not None:
            with contextlib.suppress(Exception):
                self._pre_output_listener()

    def _terminate_for_quota(self, detail: str) -> None:
        if not is_quota_kill_evidence(detail):
            return
        self._terminate_for_provider_quota(detail)

    def _terminate_for_provider_quota(
        self, detail: str, error_type: type[QuotaExhaustedError] = QuotaExhaustedError
    ) -> None:
        if not BROKEN_AGENT_OUTPUT_GRACE_SECONDS:
            return
        with self._refusal_lock:
            if self._result_was_delivered():
                return
            outcome = self._attempt_supervisor().act(ProviderErrorObserved(detail))
            if outcome is None:
                return
            returncode = outcome.returncode
            self._quota_error = error_type(
                _agent_command_name(self._config),
                detail,
                returncode=0 if returncode is None else returncode,
                issuer=TerminationIssuer.QUOTA_DETECTOR.value,
                parsed_output=[detail],
            )
        self._lines_event.set()

    def _raise_if_fresh_agy_log_has_quota(self) -> None:
        refusal = agy_log_quota_refusal(self._agy_cli_log)
        if refusal is not None:
            self._terminate_for_quota(refusal)

    def _raise_if_quota_exhausted(self, watchdog: IdleWatchdog | None = None) -> None:
        self._raise_if_fresh_agy_log_has_quota()
        self._raise_noticed_refusal(watchdog)

    def _raise_noticed_refusal(self, watchdog: IdleWatchdog | None) -> None:
        if self._quota_error is not None:
            if watchdog is not None:
                _record_watchdog_evidence(self.termination_recorder, watchdog)
            publish_attempt_facts(self._quota_error, self.termination_recorder)
            raise self._quota_error

    def _clean_exit_is_enough(self, watchdog: IdleWatchdog) -> bool:
        return self._exit_zero_needs_no_evidence and watchdog.has_any_output()

    def _raise_if_output_ended_on_a_refusal(
        self, watchdog: IdleWatchdog, stderr_reader: threading.Thread | None
    ) -> None:
        if self._clean_exit_is_enough(watchdog):
            with self._refusal_lock:
                if self._quota_error is not None and self._quota_error.returncode != 0:
                    self._raise_noticed_refusal(watchdog)
            return
        self._join_stderr_reader(stderr_reader)
        with self._refusal_lock:
            self._raise_if_quota_exhausted(watchdog)

    def _join_stderr_reader(self, stderr_reader: threading.Thread | None) -> None:
        if stderr_reader is not None:
            with contextlib.suppress(RuntimeError):
                stderr_reader.join(timeout=max(self._policy.drain_window_seconds, 0.5))

    def _terminate_completed_process(self) -> None:
        if self._completion_is_terminal is None:
            return
        self._attempt_supervisor().act(CompletionObserved())

    def _agent_has_no_child(self) -> bool:
        return self._busy_descendants.has_no_child(self._handle.pid)

    def _descendants_busy(self) -> bool:
        try:
            return self._busy_descendants.busy(self._handle.pid)
        except (OSError, RuntimeError, ValueError, AttributeError):
            return False

    def _classify_quiet(self) -> AgentExecutionState:
        with contextlib.suppress(OSError, RuntimeError, ValueError, AttributeError):
            self._strategy.observe_processes(
                live=self._busy_descendants.live_pids(self._handle.pid),
                busy=self._busy_descendants.busy_pids(self._handle.pid),
            )
        try:
            reported = self._strategy.classify_quiet(self._handle, self._probe)
        except (OSError, RuntimeError, ValueError, AttributeError):
            if self._handle.poll() is not None:
                logger.opt(exception=True).debug(
                    "idle watchdog: classify_quiet raised after exit; defaulting to ACTIVE"
                )
                return AgentExecutionState.ACTIVE
            logger.opt(exception=True).debug(
                "idle watchdog: classify_quiet raised; defaulting to WAITING_ON_CHILD"
            )
            return AgentExecutionState.WAITING_ON_CHILD
        return quiet_state_with_busy_descendants(reported, self._descendants_busy)

    def _check_fire(
        self, watchdog: IdleWatchdog, verdict: WatchdogVerdict
    ) -> tuple[list[str], _IdleStreamTimeoutError] | None:
        raw_config: object = getattr(self, "_config", None)
        if isinstance(raw_config, AgentConfig):
            _raise_on_relay_health_error(self, _agent_command_name(raw_config))
        if verdict != WatchdogVerdict.FIRE:
            return None
        if self._policy.idle_timeout_seconds is None and self._policy.max_session_seconds is None:
            return None
        fire_reason = watchdog.last_fire_reason
        if fire_reason is None:
            return None
        fire_reason = _reclassify_supervisor_idle_fire(
            fire_reason,
            self._handle,
            self.termination_recorder,
            completion_gated=self._completion_is_terminal is not None,
        )
        timeout_val = (
            self._policy.max_session_seconds
            if fire_reason == WatchdogFireReason.SESSION_CEILING_EXCEEDED
            else self._policy.no_progress_quiet_seconds
            if fire_reason == WatchdogFireReason.NO_PROGRESS_QUIET
            else self._policy.idle_timeout_seconds
        ) or 0.0
        captured_session_id = self._captured_session_id
        resume_safe = _is_resumable_fire_reason(fire_reason)
        logger.warning(
            "idle watchdog firing reason={} idle_elapsed={}s cumulative_waiting={}s "
            "last_activity_kind={} resume_safe={} resumable_session_id={}",
            fire_reason,
            round(watchdog.idle_elapsed_seconds(self._clock.monotonic()), 1),
            round(watchdog.cumulative_waiting_on_child_seconds, 1),
            self._last_activity_kind,
            resume_safe,
            captured_session_id,
        )
        with self._lines_lock:
            pending = list(self._lines_queue)
            self._lines_queue.clear()
        outcome = self._attempt_supervisor().act(SilenceObserved(fire_reason))
        if outcome is None:
            return None
        _record_watchdog_evidence(self.termination_recorder, watchdog)
        hs_event = self._last_hard_stop[0]
        hard_stop_diag = hs_event.diagnostic if hs_event is not None else None
        now = self._clock.monotonic()
        evidence_block = {
            "evidence_summary": watchdog.last_evidence_summary(now).to_dict_list(),
        }
        merged_diag: dict[str, object] = dict(evidence_block)
        merged_diag["resumable_session_id"] = captured_session_id
        merged_diag["resume_safe"] = resume_safe
        snapshot_method: object = getattr(watchdog, "diagnostic_snapshot", None)
        if callable(snapshot_method):
            try:
                snapshot_obj: dict[str, object] | None = snapshot_method(now=now)
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                snapshot_obj = None
            if snapshot_obj:
                merged_diag["watchdog_snapshot"] = snapshot_obj
        repetition_diag_method: object = getattr(watchdog, "repetition_diagnostic", None)
        if callable(repetition_diag_method):
            try:
                repetition_diag: dict[str, str | int] | None = repetition_diag_method()
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                repetition_diag = None
            if repetition_diag:
                merged_diag.update(repetition_diag)
        if hard_stop_diag is not None:
            for key, value in hard_stop_diag.items():
                if key not in merged_diag:
                    merged_diag[key] = value
        _alive_by_signal: object = getattr(watchdog, "last_alive_by", None)
        _child_alive = _alive_by_signal is not None
        _append_conflict_termination_diagnostic(merged_diag, watchdog, fire_reason, now)
        typed_exc = IdleWatchdogKilledError(
            reason=fire_reason.value,
            signal=15,
            evidence_summary=str(merged_diag),
            child_alive=_child_alive,
            resumable_session_id=captured_session_id,
            issuer=fire_reason.value,
            runtime_event=current_runtime_event(),
        )
        wrapper = _IdleStreamTimeoutError(
            timeout_val,
            fire_reason,
            diagnostic=cast(
                "dict[str, str | int | float | bool | list[object]] | None",
                merged_diag,
            ),
        )
        wrapper.__cause__ = typed_exc
        return pending, wrapper

    def _capture_pending(self, pending_lines: list[str]) -> list[str]:
        for line in pending_lines:
            with contextlib.suppress(Exception):
                self._raw_overflow.append(line)
        return pending_lines

    def _raise_timeout_result(
        self, result: tuple[list[str], _IdleStreamTimeoutError]
    ) -> Iterator[str]:
        pending_lines, exc = result
        yield from self._capture_pending(pending_lines)
        publish_attempt_facts(exc, self.termination_recorder)
        raise exc

    def _teardown_read_lines(
        self,
        watchdog: IdleWatchdog,
        sink_token: Token[Callable[[str], None] | None],
        subagent_token: Token[Callable[[str], None] | None],
        reader: threading.Thread,
        stderr_reader: threading.Thread | None,
    ) -> None:
        with contextlib.suppress(RuntimeError):
            reader.join(timeout=max(self._policy.drain_window_seconds, 0.5))
        self._join_stderr_reader(stderr_reader)
        self._publish_bounded_stderr()
        self._capture_abandoned_lines()
        _record_watchdog_evidence(self.termination_recorder, watchdog)
        watchdog.record_invocation_end()
        if self._remove_relay_sink is not None:
            self._remove_relay_sink()
            self._remove_relay_sink = None
        reset_active_sink(sink_token)
        reset_subagent_sink(subagent_token)
        if self._monitor is not None:
            self._monitor.set_on_event(None)
        if self._opencode_subagent_probe is not None:
            self._opencode_subagent_probe.close()
            self._opencode_subagent_probe = None
        self._raw_overflow.close()
        self._unsubscribe()

    def _capture_abandoned_lines(self) -> None:
        with self._lines_lock:
            pending = list(self._lines_queue)
            self._lines_queue.clear()
        for line in pending:
            with contextlib.suppress(Exception):
                self._raw_overflow.append(line)

    def _record_line_activity(self, watchdog: IdleWatchdog, queued_line: str) -> None:
        if self._opencode_throttle is not None:
            self._opencode_throttle.observe_output(queued_line)
        _record_parser_subagent_activity(self._parser_key, watchdog, queued_line)
        activity_signal = self._strategy.classify_activity_line(queued_line)
        if activity_signal is None:
            self._last_activity_meaningful[0] = False
            return
        activity_signal = with_prompt_echo_flag(activity_signal, queued_line, self._input_prompt)
        if (
            activity_signal.kind != AgentActivityKind.LIFECYCLE
            and not activity_signal.is_harness_echo
        ):
            watchdog.record_any_output(byte_size=utf8_size(queued_line))
        self._last_activity_kind = str(activity_signal.kind)
        _observe_attempt_event(self, activity_signal)
        self._last_activity_meaningful[0] = (
            activity_signal.kind not in _NON_MEANINGFUL_ACTIVITY_KINDS
            and not activity_signal.is_harness_echo
        )
        if activity_signal.is_harness_echo:
            watchdog.record_prompt_echo(queued_line)
            return
        if activity_signal.kind == AgentActivityKind.ERROR_LINE:
            watchdog.record_error_activity(activity_signal.raw)
        elif activity_signal.kind == AgentActivityKind.PROGRESS_REPORT:
            watchdog.record_progress_report(activity_signal.raw)
        elif activity_signal.kind == AgentActivityKind.LIFECYCLE:
            watchdog.record_lifecycle_activity()
        elif activity_signal.kind == AgentActivityKind.TOOL_USE:
            tool_call = _extract_tool_call_from_activity_signal(activity_signal.raw)
            if tool_call is not None:
                tool_name, tool_args = tool_call
                call_id = _extract_tool_call_id_from_activity_signal(activity_signal.raw)
                watchdog.record_tool_call_activity(tool_name, tool_args, call_id=call_id)
                note_started_command(
                    watchdog,
                    activity_signal.raw,
                    tool_call,
                    agent_has_no_child=self._agent_has_no_child,
                )
                took_seconds = extract_finished_call_seconds(activity_signal.raw)
                if took_seconds is not None:
                    watchdog.record_tool_call_duration(took_seconds)
            watchdog.record_tool_use_activity()
        elif activity_signal.kind == AgentActivityKind.TOOL_RESULT:
            call_id = extract_tool_result_call_id(activity_signal.raw)
            watchdog.record_tool_result_activity(call_id=call_id)
        else:
            watchdog.record_activity()
        if activity_signal.error_message is not None:
            watchdog.record_error_activity(activity_signal.error_message)

    def _evaluate_idle_fire(
        self, watchdog: IdleWatchdog
    ) -> tuple[list[str], _IdleStreamTimeoutError] | None:
        return self._check_fire(watchdog, watchdog.evaluate(classify_quiet=self._classify_quiet))

    def _run_drain_window(
        self, watchdog: IdleWatchdog, drain_deadline: float | None
    ) -> tuple[list[str], _IdleStreamTimeoutError] | None:
        while True:
            self._poll_opencode_subagent_probe()
            result = self._evaluate_idle_fire(watchdog)
            if result is not None:
                return result
            if (
                drain_deadline is None
                and self._handle.poll() is not None
                and (
                    self._policy.profile.value != "activity_only"
                    or self._classify_quiet() != AgentExecutionState.WAITING_ON_CHILD
                )
            ):
                return None
            if drain_deadline is not None and self._clock.monotonic() >= drain_deadline:
                return None
            if self._policy.idle_timeout_seconds is None:
                return None
            self._clock.wait_for_event(self._lines_event, self._policy.idle_poll_interval_seconds)

    def _finish_reader_done(
        self, watchdog: IdleWatchdog, stderr_reader: threading.Thread | None = None
    ) -> tuple[list[str], _IdleStreamTimeoutError] | None:
        _raise_on_relay_health_error(self, _agent_command_name(self._config))
        self._strategy.observe_stream_end()
        if self._finish_terminal_completion(may_wait_for_children=False):
            return None
        self._raise_if_output_ended_on_a_refusal(watchdog, stderr_reader)
        drain_deadline = (
            None
            if self._policy.profile.value == "activity_only"
            else (
                self._clock.monotonic()
                + (self._policy.drain_window_seconds or 0)
                + (
                    self._policy.idle_poll_interval_seconds
                    if self._policy.drain_window_seconds
                    and self._policy.idle_timeout_seconds is not None
                    else 0
                )
            )
        )
        return self._run_drain_window(watchdog, drain_deadline)

    def _reader_finished_within_poll_interval(self) -> bool:
        return self._reader_finished.wait(timeout=self._policy.descendant_wait_poll_seconds)

    def _finish_parent_exit_with_open_stream(self, watchdog: IdleWatchdog) -> bool:
        returncode = observed_returncode(self._handle)
        if returncode is None:
            return False
        post_exit = PostExitWatchdog(self._policy, self._clock)

        def classify_stream_state() -> AgentExecutionState:
            fire = self._evaluate_idle_fire(watchdog)
            if fire is not None:
                pending, wrapper = fire
                self._capture_pending(pending)
                publish_attempt_facts(wrapper, self.termination_recorder)
                raise wrapper
            with self._lines_lock:
                reader_done = self._reader_done[0]
            return (
                AgentExecutionState.RESUMABLE_CONTINUE
                if reader_done
                else AgentExecutionState.WAITING_ON_CHILD
            )

        verdict = post_exit.wait_descendant_quiesce(classify_stream_state)
        if verdict != PostExitVerdict.FIRE_DESCENDANT_HANG:
            return False
        if self._reader_finished_within_poll_interval():
            return False
        if returncode != 0 or not self._clean_exit_is_enough(watchdog):
            self._raise_if_quota_exhausted(watchdog)
        self._attempt_supervisor().act(PostExitHangObserved(verdict))
        return True

    def _build_opencode_subagent_probe(
        self, watchdog: IdleWatchdog
    ) -> OpenCodeSubagentSessionProbe | None:
        strategy = self._strategy
        if not isinstance(strategy, OpenCodeExecutionStrategy):
            return None
        source = self._opencode_child_part_source
        if source is None:
            try:
                db_path = default_opencode_db_path()
            except (OSError, RuntimeError):
                logger.debug("opencode subagent probe: store path unresolved (suppressed)")
                return None
            if db_path is None:
                return None
            source = SqliteOpenCodeChildPartSource(db_path, monotonic=self._clock.monotonic)

        def _parent_session_id() -> str | None:
            return self._captured_session_id or self._expected_session_id

        def _subagent_sink(summary: str) -> None:
            watchdog.record_subagent_work(description=summary)
            watchdog.record_child_activity()

        return OpenCodeSubagentSessionProbe(
            source=source,
            parent_session_id=_parent_session_id,
            subagent_sink=_subagent_sink,
            child_progress_sink=strategy.record_native_child_progress,
            child_end_sink=strategy.record_native_child_end,
            monotonic=self._clock.monotonic,
        )

    def _build_process_monitor(self) -> ProcessMonitor | None:
        subagent_pid_source = self._build_subagent_pid_source()
        registry, scope_prefix = self._strategy_registry_and_prefix()
        return _make_process_monitor(
            self._handle,
            self._config,
            self._policy,
            subagent_pid_source,
            registry=registry,
            scope_prefix=scope_prefix,
        )

    def read_lines(self) -> Iterator[str]:
        process_monitor = self._build_process_monitor()
        self._process_monitor = process_monitor
        watchdog = IdleWatchdog(
            self._policy,
            self._clock,
            listener=self._on_waiting_event,
            corroborator=self._corroborate,
            process_monitor=process_monitor,
            connectivity_state_provider=self._connectivity_state_provider,
        )
        if self._is_waiting_state_provider is not None:
            watchdog.set_is_waiting_state(self._is_waiting_state_provider())
        watchdog.record_invocation_start()
        if self._expected_session_id is not None:
            watchdog.record_session_id_capture(self._expected_session_id)
        self._watchdog = watchdog
        if self._captured_session_id is not None:
            watchdog.record_session_id_capture(self._captured_session_id)

        sink_token, subagent_token = self._bind_watchdog_monitors_and_sinks(watchdog)
        self._opencode_subagent_probe = self._build_opencode_subagent_probe(watchdog)
        stderr_reader = self._start_stderr_thread()
        reader = self._start_read_thread()
        try:
            while True:
                _raise_on_relay_health_error(self, _agent_command_name(self._config))
                self._lines_event.clear()
                self._raise_if_quota_exhausted(watchdog)
                self._poll_opencode_subagent_probe()
                queued_line: str | None = None
                is_done = False
                with self._lines_lock:
                    if self._lines_queue:
                        queued_line = _pop_queue_line(self._lines_queue)
                    elif self._reader_done[0]:
                        is_done = True

                if queued_line is not None:
                    self._record_line_activity(watchdog, queued_line)
                    self._strategy.observe_line(queued_line)
                    self._raw_overflow.append(queued_line)
                    yield queued_line
                    if self._finish_terminal_completion():
                        break
                    result = self._check_fire(
                        watchdog, watchdog.evaluate(classify_quiet=self._classify_quiet)
                    )
                    if result is not None:
                        yield from self._raise_timeout_result(result)
                    continue

                if is_done:
                    result = self._finish_reader_done(watchdog, stderr_reader)
                    if result is not None:
                        yield from self._raise_timeout_result(result)
                    break

                if self._finish_terminal_completion() or self._finish_parent_exit_with_open_stream(
                    watchdog
                ):
                    break

                self._stop_when_provider_stays_throttled()
                self._raise_if_quota_exhausted(watchdog)
                result = self._check_fire(
                    watchdog, watchdog.evaluate(classify_quiet=self._classify_quiet)
                )
                if result is not None:
                    yield from self._raise_timeout_result(result)

                check_broken_agent_timer(
                    self._handle,
                    watchdog,
                    _agent_command_name(self._config),
                    self._process_teardown,
                    termination_recorder=self.termination_recorder,
                    execution_strategy=self._strategy,
                )
                self._clock.wait_for_event(
                    self._lines_event, self._policy.idle_poll_interval_seconds
                )

        finally:
            self._teardown_read_lines(
                watchdog,
                sink_token,
                subagent_token,
                reader,
                stderr_reader,
            )


def completion_evidence_gates_reader(ctx: AgentRunCtx) -> bool:
    return bool(ctx.requires_completion_evidence) or ctx.policy.profile.value == "activity_only"


def _append_conflict_termination_diagnostic(
    diagnostic: dict[str, object],
    watchdog: IdleWatchdog,
    fire_reason: WatchdogFireReason,
    now: float,
) -> None:
    if fire_reason not in {
        WatchdogFireReason.CONFLICT_INACTIVITY,
        WatchdogFireReason.OPERATOR_CAP_REACHED,
    }:
        return
    snapshot = watchdog.diagnostic_snapshot(now=now)
    diagnostic["last_activity_kind"] = snapshot.get("last_activity_kind")
    diagnostic["last_activity_at"] = snapshot.get("last_activity_at")
    diagnostic["invocation_elapsed_seconds"] = snapshot.get("invocation_elapsed_seconds")


def _spawn_process_with_agy_log_offset(
    argv: list[str],
    spawn_options: SpawnOptions,
    ctx: AgentRunCtx,
) -> tuple[ManagedProcess, tuple[Path, int] | None]:
    agy_cli_log = (
        agy_cli_log_start_offset(ctx.agy_cli_log_path)
        if ctx.config.transport == AgentTransport.AGY
        else None
    )
    handle = get_process_manager().spawn(argv, spawn_options)
    report_spawn(handle.pid)
    return handle, agy_cli_log


def _agent_process_label(ctx: AgentRunCtx) -> str:
    scope = (ctx.extra_env or {}).get(str(AGENT_LABEL_SCOPE_ENV))
    if scope:
        return f"invoke:{scope}:{_agent_command_name(ctx.config)}"
    return f"invoke:{_agent_command_name(ctx.config)}"


def _terminate_hung_process_exit(
    handle: ManagedProcess,
    ctx: AgentRunCtx,
    recorder: _TerminationRecorder,
    verdict: PostExitVerdict,
) -> None:
    if verdict != PostExitVerdict.FIRE_PROCESS_EXIT_HANG:
        return
    supervisor = AttemptSupervisor.for_recorder(
        recorder, handle, process_teardown=ctx.process_teardown
    )
    outcome = supervisor.act(PostExitHangObserved(verdict))
    if outcome is None:
        return
    raise _IdleStreamTimeoutError(
        ctx.policy.process_exit_wait_seconds,
        WatchdogFireReason.PROCESS_EXIT_HANG,
    )


def _run_subprocess_and_read_lines(
    cmd: list[str],
    ctx: AgentRunCtx,
) -> Generator[str, None, AttemptEnded]:
    clock: Clock = ctx.clock or SystemClock()
    argv, stdin_prompt = split_prompt_for_stdin_delivery(cmd, ctx.config)
    spawn_options = (
        SpawnOptions(
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE,
            cwd=str(ctx.workspace_path) if ctx.workspace_path is not None else None,
            env=_subprocess_env(ctx.extra_env),
            start_new_session=True,
            label=_agent_process_label(ctx),
            text=True,
        )
        if stdin_prompt is not None
        else SpawnOptions(
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            cwd=str(ctx.workspace_path) if ctx.workspace_path is not None else None,
            env=_subprocess_env(ctx.extra_env),
            start_new_session=True,
            label=_agent_process_label(ctx),
            text=True,
        )
    )
    handle, agy_cli_log = _spawn_process_with_agy_log_offset(argv, spawn_options, ctx)
    supervisor = AttemptSupervisor(handle, process_teardown=ctx.process_teardown)
    strategy = ctx.execution_strategy or GenericExecutionStrategy()
    probe: LivenessProbe = ctx.liveness_probe or DefaultLivenessProbe()
    with handle:
        stdout_pipe = handle.stdout
        if stdout_pipe is None:
            msg = "Failed to capture stdout"
            supervisor.teardown_subtree_for_observation(StartupFailureObserved(msg))
            raise AgentInvocationError(_agent_command_name(ctx.config), -1, msg)

        completion_run_id = completion_run_id_from_extra_env(ctx.extra_env)
        broker_secret = parent_broker_secret()

        def completion_is_terminal() -> bool:
            if (
                not completion_evidence_gates_reader(ctx)
                or ctx.workspace_path is None
                or broker_secret is None
            ):
                return False
            signals = (ctx.evaluate_completion_fn or evaluate_completion)(
                ctx.workspace_path,
                required_artifact=ctx.required_artifact,
                run_id=completion_run_id,
                sentinel_secret=broker_secret,
                receipt_secret=broker_secret,
            )
            return completion_signals_terminal(signals)

        reader_ctx = ProcessReaderCtx(
            config=ctx.config,
            policy=ctx.policy,
            execution_strategy=ctx.execution_strategy,
            liveness_probe=ctx.liveness_probe,
            process_teardown=ctx.process_teardown,
            waiting_listener=ctx.waiting_listener,
            pre_output_listener=ctx.pre_output_listener,
            monitor=ctx.monitor,
            expected_session_id=ctx.expected_session_id,
            workspace_path=ctx.workspace_path,
            connectivity_state_provider=ctx.connectivity_state_provider,
            is_waiting_state_provider=ctx.is_waiting_state_provider,
            completion_is_terminal=(
                completion_is_terminal if completion_evidence_gates_reader(ctx) else None
            ),
            changes_the_project=ctx.changes_the_project,
            input_prompt=ctx.input_prompt,
            relay_activity_sink_register=ctx.relay_activity_sink_register,
            relay_health_error=ctx.relay_health_error,
            exit_zero_needs_no_evidence=exit_zero_needs_no_evidence(
                requires_completion_evidence=ctx.requires_completion_evidence,
                required_artifact=ctx.required_artifact,
            ),
        )
        reader = ProcessLineReader(
            handle,
            reader_ctx,
            clock,
            agy_cli_log=agy_cli_log,
            supervisor=supervisor,
        )
        lines_iter = reader.read_lines()
        if stdin_prompt is not None:
            _deliver_prompt_on_stdin(handle, stdin_prompt)
        parsed_output: deque[str] = deque(maxlen=_MAX_PARSED_OUTPUT_LINES)
        explicit_completion_seen = False
        captured_session_id: str | None = None
        try:
            if ctx.show_progress:
                agent_name = _agent_command_name(ctx.config)
                progress_iter = cast(
                    "Iterator[str]",
                    tqdm(
                        lines_iter,
                        desc=f"[{agent_name}]",
                        unit="line",
                        leave=False,
                        file=sys.stdout,
                    ),
                )
                for line in progress_iter:
                    stripped_line = line.rstrip()
                    parsed_output.append(stripped_line)
                    explicit_completion_seen = explicit_completion_seen or (
                        _EXPLICIT_COMPLETION_MARKER in stripped_line
                    )
                    session_id = extract_transport_session_id_from_line(stripped_line)
                    if session_id is not None:
                        captured_session_id = session_id
                    yield line
            else:
                for line in lines_iter:
                    stripped_line = line.rstrip()
                    parsed_output.append(stripped_line)
                    explicit_completion_seen = explicit_completion_seen or (
                        _EXPLICIT_COMPLETION_MARKER in stripped_line
                    )
                    session_id = extract_transport_session_id_from_line(stripped_line)
                    if session_id is not None:
                        captured_session_id = session_id
                    yield line

            if ctx.policy.profile.value != "activity_only":
                post_exit = PostExitWatchdog(ctx.policy, clock)
                verdict = post_exit.wait_for_process_exit(lambda: handle.poll() is not None)
                _terminate_hung_process_exit(handle, ctx, reader.termination_recorder, verdict)
        except _IdleStreamTimeoutError as exc:
            converted = _convert_idle_stream_timeout_to_agent_error(
                _agent_command_name(ctx.config),
                exc,
                tuple(parsed_output),
                explicit_completion_seen=explicit_completion_seen,
                captured_session_id=captured_session_id,
                expected_session_id=reader_ctx.expected_session_id,
            )
            _attach_fire_attempt_facts(exc, converted, handle, reader.termination_recorder)
            raise converted from exc

        (
            evidence_summary_str,
            last_tool_call_str,
            elapsed_value,
            transcript_tail,
        ) = collect_r7_diagnostic_fields(
            reader=reader,
            clock=clock,
            parsed_output=parsed_output,
        )

        check_process_result(
            handle,
            _agent_command_name(ctx.config),
            list(parsed_output),
            CompletionCheckOptions(
                execution_strategy=strategy,
                workspace_path=ctx.workspace_path,
                liveness_probe=probe,
                policy=ctx.policy,
                required_artifact=ctx.required_artifact,
                requires_completion_evidence=ctx.requires_completion_evidence,
                explicit_completion_seen=explicit_completion_seen,
                captured_session_id=captured_session_id,
                completion_run_id=completion_run_id,
                evaluate_completion_fn=ctx.evaluate_completion_fn,
                last_observed_tool_call=last_tool_call_str,
                last_evidence_summary=evidence_summary_str,
                elapsed_seconds=elapsed_value,
                has_meaningful_output=_has_meaningful_output_from_reader(reader),
                input_prompt=ctx.input_prompt,
                transcript_tail=transcript_tail,
                sentinel_secret=parent_broker_secret(),
                receipt_secret=parent_broker_secret(),
                activity_only_supervision=ctx.policy.profile.value == "activity_only",
                agy_cli_log_path=None if agy_cli_log is None else agy_cli_log[0],
                agy_cli_log_start=0 if agy_cli_log is None else agy_cli_log[1],
            ),
            _clock=clock,
            termination_recorder=supervisor.recorder,
        )
        return AttemptEnded(facts=supervisor.recorder.facts())


def _read_lines_from_process(
    handle: ManagedProcess,
    *,
    ctx: ProcessReaderCtx,
    _clock: Clock | None = None,
) -> Iterator[str]:
    clock: Clock = _clock or SystemClock()
    return ProcessLineReader(handle, ctx, clock).read_lines()


def _has_meaningful_output_from_reader(reader: object) -> bool | None:
    watchdog: IdleWatchdog | None = getattr(reader, "_watchdog", None)
    if watchdog is None:
        return None
    try:
        return bool(watchdog.has_meaningful_output())
    except (OSError, RuntimeError, ValueError, AttributeError):
        return None


def collect_r7_diagnostic_fields(
    *,
    reader: object,
    clock: Clock,
    parsed_output: deque[str],
) -> tuple[str | None, str | None, float | None, tuple[str, ...]]:
    watchdog_for_diag: IdleWatchdog | None = getattr(reader, "_watchdog", None)
    if watchdog_for_diag is None:
        return None, None, None, ()
    diag_now = clock.monotonic()
    try:
        evidence_summary_obj = watchdog_for_diag.last_evidence_summary(diag_now)
        evidence_summary_str: str | None = str(evidence_summary_obj.to_dict_list())
    except (OSError, RuntimeError, ValueError, AttributeError):
        evidence_summary_str = None
    try:
        last_tool_call_obj: object = watchdog_for_diag.diagnostic_snapshot(now=diag_now).get(
            "current_subagent_tool_call"
        )
        last_tool_call_str: str | None = (
            str(last_tool_call_obj) if last_tool_call_obj is not None else None
        )
    except (OSError, RuntimeError, ValueError, AttributeError):
        last_tool_call_str = None
    try:
        elapsed_value: float | None = round(watchdog_for_diag.invocation_elapsed_seconds, 1)
    except (OSError, RuntimeError, ValueError, AttributeError):
        elapsed_value = None
    transcript_tail: tuple[str, ...] = tuple(list(parsed_output)[-10:])
    return (
        evidence_summary_str,
        last_tool_call_str,
        elapsed_value,
        transcript_tail,
    )
