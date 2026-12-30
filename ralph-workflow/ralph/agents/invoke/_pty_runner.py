from __future__ import annotations

import contextlib
import dataclasses
from collections import deque
from typing import TYPE_CHECKING, Protocol, TypeGuard, runtime_checkable

from ralph.agents._agy_upstream_diagnostic import agy_cli_log_start_offset
from ralph.agents._broker_secret import parent_broker_secret
from ralph.agents.execution_state import GenericExecutionStrategy
from ralph.agents.idle_watchdog import PostExitVerdict, PostExitWatchdog, WatchdogFireReason
from ralph.agents.invoke._completion import (
    CompletionCheckOptions,
    check_process_result,
    completion_run_id_from_extra_env,
    termination_issuer_for_fire_reason,
)
from ralph.agents.invoke._completion_termination import (
    AttemptEnded,
    publish_attempt_facts,
)
from ralph.agents.invoke._errors import (
    AgentInactivityTimeoutError,
    InactivityTimeoutOpts,
    _IdleStreamTimeoutError,
)
from ralph.agents.invoke._invoke_options import report_spawn
from ralph.agents.invoke._process_reader import (
    _MAX_PARSED_OUTPUT_LINES,
    _agent_command_name,
    _agent_process_label,
    _has_meaningful_output_from_reader,
    _is_resumable_fire_reason,
    _subprocess_env,
    collect_r7_diagnostic_fields,
)
from ralph.agents.invoke._pty_extras import PtyExtras
from ralph.agents.invoke._pty_helpers import _visible_tui_text
from ralph.agents.invoke._pty_line_reader import PtyLineReader
from ralph.agents.invoke._pty_transcript import existing_transcript_names
from ralph.agents.invoke._session import (
    _EXPLICIT_COMPLETION_MARKER,
    _bounded_output_lines,
    extract_transport_session_id_with_visible_tui,
)
from ralph.agents.invoke.attempt_supervision import (
    AttemptSupervisor,
    PostExitHangObserved,
)
from ralph.agents.invoke.idle_diagnostic import as_idle_diagnostic
from ralph.agents.timeout_clock import Clock, SystemClock
from ralph.config.enums import AgentTransport
from ralph.process.liveness import DefaultLivenessProbe, LivenessProbe
from ralph.process.manager import (
    ProcessTerminationIssuer,
    PtySpawnOptions,
    get_process_manager,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from ralph.agents.invoke._agent_run_ctx import AgentRunCtx
    from ralph.process.manager import ManagedPtyProcess
    from ralph.process.teardown import ProcessTeardown


class _CompletionExitSentReader(Protocol):
    @property
    def completion_exit_sent(self) -> bool: ...


def _raise_idle_stream_timeout(timeout_seconds: float, reason: WatchdogFireReason) -> None:
    raise _IdleStreamTimeoutError(timeout_seconds, reason)


@runtime_checkable
class _ClosableIterator(Protocol):
    def close(self) -> None: ...


def _has_completion_exit_sent(reader: object) -> TypeGuard[_CompletionExitSentReader]:
    return hasattr(reader, "completion_exit_sent")


def _completion_exit_sent(reader: object) -> bool:
    return _has_completion_exit_sent(reader) and reader.completion_exit_sent


def _has_close(iterator: object) -> TypeGuard[_ClosableIterator]:
    return isinstance(iterator, _ClosableIterator)


def _close_iterator(iterator: object) -> None:
    if _has_close(iterator):
        with contextlib.suppress(Exception):
            iterator.close()


def _terminate_pty_tree(supervisor: AttemptSupervisor) -> None:
    supervisor.cleanup(ProcessTerminationIssuer.INVOKE_TEARDOWN, terminate=True)


def _process_teardown(ctx: AgentRunCtx) -> ProcessTeardown | None:
    return ctx.process_teardown if hasattr(ctx, "process_teardown") else None


def _spawn_pty_with_agy_log_offset(
    cmd: list[str],
    ctx: AgentRunCtx,
) -> tuple[ManagedPtyProcess, tuple[Path, int] | None]:
    config: object = ctx.config
    transport: object = getattr(config, "transport", None)
    agy_cli_log = (
        agy_cli_log_start_offset(ctx.agy_cli_log_path)
        if isinstance(transport, AgentTransport) and transport is AgentTransport.AGY
        else None
    )
    handle = get_process_manager().spawn_pty(
        cmd,
        PtySpawnOptions(
            cwd=str(ctx.workspace_path) if ctx.workspace_path is not None else None,
            env=_subprocess_env(ctx.extra_env),
            label=_agent_process_label(ctx),
        ),
    )
    report_spawn(handle.pid)
    return handle, agy_cli_log


def run_pty_and_read_lines(
    cmd: list[str],
    ctx: AgentRunCtx,
    extras: PtyExtras | None = None,
) -> Generator[str, None, AttemptEnded | None]:
    _extras = extras or PtyExtras()
    expected_session_id = _extras.expected_session_id
    completion_run_id = completion_run_id_from_extra_env(ctx.extra_env)
    if _extras.stop_sentinel_path is not None:
        with contextlib.suppress(FileNotFoundError):
            _extras.stop_sentinel_path.unlink()
    clock: Clock = ctx.clock or SystemClock()
    if (
        isinstance(_extras, PtyExtras)
        and _extras.pre_existing_transcript_names is None
        and ctx.workspace_path is not None
    ):
        _extras = dataclasses.replace(
            _extras,
            pre_existing_transcript_names=existing_transcript_names(ctx.workspace_path),
        )
    handle, agy_cli_log = _spawn_pty_with_agy_log_offset(cmd, ctx)
    strategy = ctx.execution_strategy or GenericExecutionStrategy()
    probe: LivenessProbe = ctx.liveness_probe or DefaultLivenessProbe()
    supervisor = AttemptSupervisor(
        handle,
        process_teardown=_process_teardown(ctx),
    )
    with handle:
        pty_reader = PtyLineReader(
            handle,
            _agent_command_name(ctx.config),
            ctx,
            clock,
            _extras,
            agy_cli_log=agy_cli_log,
            supervisor=supervisor,
        )
        lines_iter = pty_reader.read_lines()
        termination = supervisor.recorder
        parsed_output: deque[str] = deque(maxlen=_MAX_PARSED_OUTPUT_LINES)
        explicit_completion_seen = False
        captured_session_id = expected_session_id
        try:
            if captured_session_id is not None:
                yield f"Session ID: {captured_session_id}\n"
            for line in lines_iter:
                stripped_line = line.rstrip()
                parsed_output.append(stripped_line)
                explicit_completion_seen = explicit_completion_seen or (
                    _EXPLICIT_COMPLETION_MARKER in stripped_line
                    or _EXPLICIT_COMPLETION_MARKER in _visible_tui_text(stripped_line)
                )
                session_id = extract_transport_session_id_with_visible_tui(stripped_line)
                if session_id is not None:
                    captured_session_id = session_id
                yield line

            if captured_session_id is None:
                discovered_session_id = pty_reader.discover_captured_session_id()
                if discovered_session_id is not None:
                    captured_session_id = discovered_session_id
                    yield f"Session ID: {discovered_session_id}\n"
                else:
                    captured_session_id = expected_session_id

            if not _completion_exit_sent(pty_reader):
                post_exit = PostExitWatchdog(ctx.policy, clock)
                verdict = post_exit.wait_for_process_exit(lambda: handle.poll() is not None)
                if verdict == PostExitVerdict.FIRE_PROCESS_EXIT_HANG:
                    outcome = supervisor.act(PostExitHangObserved(verdict))
                    if outcome is None:
                        return None
                    _raise_idle_stream_timeout(
                        ctx.policy.process_exit_wait_seconds,
                        WatchdogFireReason.PROCESS_EXIT_HANG,
                    )
        except _IdleStreamTimeoutError as exc:
            session_resume_safe = _is_resumable_fire_reason(exc.reason)
            if supervisor.winner is None:
                termination.record_issuer(termination_issuer_for_fire_reason(exc.reason))
                termination.record_liveness(observed=True)
            timeout_error = AgentInactivityTimeoutError(
                _agent_command_name(ctx.config),
                exc.timeout_seconds,
                _bounded_output_lines(
                    tuple(parsed_output),
                    explicit_completion_seen=explicit_completion_seen,
                ),
                InactivityTimeoutOpts(
                    reason=exc.reason,
                    session_resume_safe=session_resume_safe,
                    resumable_session_id=(
                        captured_session_id
                        or pty_reader.discover_captured_session_id()
                        or expected_session_id
                    ),
                    diagnostic=(
                        as_idle_diagnostic(exc.diagnostic) if exc.diagnostic is not None else None
                    ),
                ),
            )
            publish_attempt_facts(timeout_error, termination)
            raise timeout_error from exc
        except BaseException:
            _close_iterator(lines_iter)
            _terminate_pty_tree(supervisor)
            raise

        (
            evidence_summary_str,
            last_tool_call_str,
            elapsed_value,
            transcript_tail,
        ) = collect_r7_diagnostic_fields(
            reader=pty_reader,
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
                has_meaningful_output=_has_meaningful_output_from_reader(pty_reader),
                input_prompt=_extras.input_prompt,
                transcript_tail=transcript_tail,
                sentinel_secret=parent_broker_secret(),
                receipt_secret=parent_broker_secret(),
                activity_only_supervision=ctx.policy.profile.value == "activity_only",
                agy_cli_log_path=None if agy_cli_log is None else agy_cli_log[0],
                agy_cli_log_start=0 if agy_cli_log is None else agy_cli_log[1],
            ),
            _clock=clock,
            termination_recorder=termination,
        )
        return AttemptEnded(facts=termination.facts())
