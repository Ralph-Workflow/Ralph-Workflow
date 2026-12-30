from __future__ import annotations

import json
import threading
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import OpenCodeExecutionStrategy
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    AgentInvocationError,
    BuildCommandOptions,
    IdleStreamTimeoutError,
    ProcessReaderCtx,
    QuotaExhaustedError,
    attempt_facts_for_failure,
    build_command,
    check_process_result,
    read_lines_from_process,
)
from ralph.agents.invoke.opencode_subagent_sessions import OpenCodeChildPart
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.recovery.failure_classifier import FailureClassifier
from ralph.recovery.unavailability_reason import UnavailabilityReason

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_lead_that_stays_throttled_ends_on_the_provider_limit_not_on_silence": (
        "the grace before a refused lead is stopped rose from 60 s to 90 s; the window is still asserted on both sides"
    ),
    "test_children_that_keep_working_postpone_the_stop": (
        "the grace before a refused lead is stopped rose from 60 s to 90 s; the window is still asserted on both sides"
    ),
    "test_opencode_is_asked_to_report_its_requests_on_stderr": (
        "renamed from test_opencode_is_asked_to_report_its_errors_on_stderr: opencode now logs at INFO instead of ERROR so that Ralph also sees the lead's model requests; the exact level is still asserted"
    ),
    "test_opencode_logs_stay_out_of_the_captured_stderr": (
        "renamed from test_opencode_error_logs_stay_out_of_the_captured_stderr and extended with an INFO request line; the assertion is unchanged"
    ),
}

if TYPE_CHECKING:
    from collections.abc import Iterator

_ERROR_AT_MS = 1_798_614_359_142
_FAIR_USE = (
    "AI_APICallError: All credentials for model zai/glm-5.3 are cooling down (last error: "
    "[1313][Your account's current usage pattern does not comply with the Fair Usage Policy, and "
    "your request frequency has been limited. For details, please refer to the Subscription "
    "Service Agreement. To restore access, please submit a request.][2026123014...)"
)
_FIVE_HOUR = (
    "AI_APICallError: [1308][Usage limit reached for 5 hour. Your limit will reset at "
    "2026-12-30 18:22:23][202612301505585e1a90f6f85149ba]"
)
_ONE_CREDENTIAL_FAIR_USE = (
    "AI_APICallError: [1313][Your account's current usage pattern does not comply with the Fair "
    "Usage Policy, and your request frequency has been limited.][20261230140631d010d9885953]"
)
_KIMI_WEEKLY = (
    "AI_APICallError: [kimi-coding-apikey/kimi-for-coding] [429]: You've reached your weekly "
    "(7-day) usage limit. (reset after 2h 38m 51s)"
)
_CODEX_THRESHOLD = (
    "AI_APICallError: [codex/gpt-5.6-sol-low] All codex accounts reached configured quota "
    "threshold (reset after 1m 26s)"
)
_RESOURCE_PRESSURE = (
    "AI_APICallError: Service temporarily unavailable due to resource pressure. Retry shortly."
)
_ZAI_OVERLOADED = (
    "AI_APICallError: [zai/glm-5.3] [429]: [1305][The service may be temporarily overloaded, "
    "please try again later][202612301505585e1a90f6f85149ba] (reset after 5s)"
)
_CONNECTION_RESET = "AI_APICallError: Cannot connect to API: ECONNRESET: The socket was closed"


def _stream_error(
    detail: str = _FAIR_USE,
    *,
    small: str = "false",
    mode: str = "primary",
    session: str = "ses_lead",
    agent: str = "build",
    at: str = "2026-12-30T07:05:59.142Z",
) -> str:
    return (
        f'timestamp={at} level=ERROR run=c5e66a9e message="stream error" providerID=cliproxy '
        f"modelID=zai/glm-5.3 session.id={session} small={small} agent={agent} mode={mode} "
        f"error.error={json.dumps(detail)}\n"
    )


def _request_started(session: str = "ses_lead", *, mode: str = "primary") -> str:
    return (
        "timestamp=2026-12-30T07:06:01.150Z level=INFO run=c5e66a9e message=stream "
        f"providerID=cliproxy modelID=zai/glm-5.3 session.id={session} small=false "
        f"agent=build mode={mode}\n"
    )


def _step_start(at_ms: int) -> str:
    return json.dumps(
        {
            "type": "step_start",
            "timestamp": at_ms,
            "sessionID": "ses_lead",
            "part": {"type": "step-start"},
        }
    )


_EARLIER_OUTPUT = json.dumps(
    {
        "type": "text",
        "timestamp": _ERROR_AT_MS - 5_000,
        "sessionID": "ses_lead",
        "part": {"type": "text", "text": "Reading the plan."},
    }
)


class _Pipe:
    def __init__(self, lines: list[str], *, stay_open: bool) -> None:
        self._lines = lines
        self._stay_open = stay_open
        self.consumed = threading.Event()
        self.closed = threading.Event()

    def __iter__(self) -> Iterator[str]:
        yield from self._lines
        self.consumed.set()
        if self._stay_open:
            self.closed.wait(5)


class _Handle:
    stdin = None
    pid: int | None = None

    def __init__(self, stdout: list[str], stderr: list[str]) -> None:
        self.stdout = _Pipe(stdout, stay_open=True)
        self.stderr = _Pipe(stderr, stay_open=False)
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int | None:
        del timeout
        return self.returncode

    def terminate(self, grace_period_s: float | None = None, **_kwargs: object) -> None:
        del grace_period_s
        self.returncode = -15
        self.stdout.closed.set()


class _ClockThatStartsOnceBothPipesAreRead(FakeClock):
    def __init__(self, handle: _Handle) -> None:
        super().__init__(start=0.0)
        self.handle = handle

    def wait_for_event(self, event: threading.Event, seconds: float) -> bool:
        assert self.handle.stdout.consumed.wait(5)
        assert self.handle.stderr.consumed.wait(5)
        return super().wait_for_event(event, seconds)


class _ChildStore:
    def __init__(self, active_until: float, clock: FakeClock) -> None:
        self._active_until = active_until
        self._clock = clock
        self._writes = 0

    def fetch(self, parent_session_id: str, since_ms: int) -> list[OpenCodeChildPart]:
        del parent_session_id, since_ms
        if self._clock.monotonic() > self._active_until:
            return []
        self._writes += 1
        return [
            OpenCodeChildPart(
                "ses_child", "explore", "Map", f"prt_{self._writes}", "text", self._writes
            )
        ]

    def close(self) -> None:
        self._active_until = -1.0


def _read_until_stopped(
    *, stdout: list[str], stderr: list[str], children_write_until: float = -1.0
) -> tuple[Exception, float]:
    handle = _Handle([line + "\n" for line in stdout], stderr)
    clock = _ClockThatStartsOnceBothPipesAreRead(handle)
    with pytest.raises((QuotaExhaustedError, IdleStreamTimeoutError)) as stopped:
        list(
            read_lines_from_process(
                handle,
                ctx=ProcessReaderCtx(
                    config=AgentConfig(cmd="opencode", transport=AgentTransport.OPENCODE),
                    policy=TimeoutPolicy(
                        idle_timeout_seconds=300.0,
                        drain_window_seconds=0.0,
                        idle_poll_interval_seconds=1.0,
                        process_monitor_enabled=False,
                    ),
                    execution_strategy=OpenCodeExecutionStrategy(),
                    opencode_child_part_source=_ChildStore(children_write_until, clock),
                ),
                _clock=clock,
            )
        )
    return stopped.value, clock.monotonic()


@pytest.mark.parametrize(
    "detail", [_FAIR_USE, _FIVE_HOUR, _ONE_CREDENTIAL_FAIR_USE, _KIMI_WEEKLY, _CODEX_THRESHOLD]
)
def test_a_lead_that_stays_throttled_ends_on_the_provider_limit_not_on_silence(
    detail: str,
) -> None:
    stopped, elapsed = _read_until_stopped(stdout=[_EARLIER_OUTPUT], stderr=[_stream_error(detail)])

    assert isinstance(stopped, QuotaExhaustedError)
    assert detail in stopped.provider_quota_detail
    assert "ses_lead" not in str(stopped)
    assert 90.0 <= elapsed < 120.0


@pytest.mark.parametrize("detail", [_RESOURCE_PRESSURE, _ZAI_OVERLOADED])
def test_a_lead_that_stays_refused_by_an_overloaded_provider_cools_as_provider_unavailable(
    detail: str,
) -> None:
    stopped, elapsed = _read_until_stopped(stdout=[_EARLIER_OUTPUT], stderr=[_stream_error(detail)])

    failure = FailureClassifier().classify(
        stopped,
        phase="planning",
        agent="opencode/cliproxy/zai/glm-5.3",
        connectivity_state="online",
        facts=attempt_facts_for_failure(stopped),
    )

    assert failure.is_unavailable
    assert failure.unavailability_reason is UnavailabilityReason.PROVIDER_UNAVAILABLE
    assert detail in str(stopped)
    assert "quota" not in str(stopped)
    assert 90.0 <= elapsed < 120.0


@pytest.mark.parametrize("stdout", [[_EARLIER_OUTPUT], []])
def test_a_child_that_compacts_its_context_is_not_mistaken_for_the_lead(
    stdout: list[str],
) -> None:
    stopped, _elapsed = _read_until_stopped(
        stdout=stdout,
        stderr=[_request_started(), _stream_error(session="ses_child", agent="compaction")],
        children_write_until=200.0,
    )

    assert not isinstance(stopped, QuotaExhaustedError)


def test_a_lead_refused_before_its_first_output_is_recognised() -> None:
    stopped, _elapsed = _read_until_stopped(stdout=[], stderr=[_request_started(), _stream_error()])

    assert isinstance(stopped, QuotaExhaustedError)


def test_a_lead_that_does_not_run_in_primary_mode_is_told_apart_from_its_children() -> None:
    lead_request = _request_started(mode="subagent")
    child_compaction = _stream_error(session="ses_child", agent="compaction")

    healthy, _elapsed = _read_until_stopped(
        stdout=[_EARLIER_OUTPUT], stderr=[lead_request, child_compaction]
    )
    refused, _elapsed = _read_until_stopped(
        stdout=[], stderr=[lead_request, _stream_error(mode="subagent")]
    )

    assert not isinstance(healthy, QuotaExhaustedError)
    assert isinstance(refused, QuotaExhaustedError)


def test_the_session_id_the_lead_prints_corrects_the_first_guess() -> None:
    stopped, _elapsed = _read_until_stopped(
        stdout=[_EARLIER_OUTPUT], stderr=[_stream_error(session="ses_child", agent="compaction")]
    )

    assert not isinstance(stopped, QuotaExhaustedError)


def test_a_retry_still_in_progress_may_take_long_to_answer() -> None:
    stopped, elapsed = _read_until_stopped(
        stdout=[_EARLIER_OUTPUT], stderr=[_stream_error(), _request_started()]
    )

    assert isinstance(stopped, IdleStreamTimeoutError)
    assert elapsed >= 300.0


def test_a_request_of_a_child_does_not_stand_for_the_leads_retry() -> None:
    stopped, _elapsed = _read_until_stopped(
        stdout=[_EARLIER_OUTPUT],
        stderr=[_stream_error(), _request_started("ses_child", mode="subagent")],
    )

    assert isinstance(stopped, QuotaExhaustedError)


def test_a_retry_that_is_refused_again_does_not_restart_the_wait() -> None:
    stopped, elapsed = _read_until_stopped(
        stdout=[_EARLIER_OUTPUT], stderr=[_stream_error(), _request_started(), _stream_error()]
    )

    assert isinstance(stopped, QuotaExhaustedError)
    assert elapsed < 120.0


def test_a_retry_that_gets_through_leaves_the_agent_alone() -> None:
    stopped, elapsed = _read_until_stopped(
        stdout=[_EARLIER_OUTPUT, _step_start(_ERROR_AT_MS + 2_500)], stderr=[_stream_error()]
    )

    assert isinstance(stopped, IdleStreamTimeoutError)
    assert elapsed >= 300.0


def test_a_retry_that_got_through_between_two_errors_restarts_the_wait() -> None:
    stopped, _elapsed = _read_until_stopped(
        stdout=[_EARLIER_OUTPUT, _step_start(_ERROR_AT_MS + 2_500)],
        stderr=[_stream_error(), _stream_error(at="2026-12-30T07:06:59.142Z")],
    )

    assert isinstance(stopped, QuotaExhaustedError)


def test_children_that_keep_working_postpone_the_stop() -> None:
    stopped, elapsed = _read_until_stopped(
        stdout=[_EARLIER_OUTPUT],
        stderr=[_stream_error()],
        children_write_until=200.0,
    )

    assert isinstance(stopped, QuotaExhaustedError)
    assert 290.0 <= elapsed < 300.0


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(_stream_error(mode="subagent", session="ses_child"), id="child session"),
        pytest.param(_stream_error(small="true"), id="title request"),
        pytest.param(_stream_error(_CONNECTION_RESET), id="not a limit"),
        pytest.param(f"tool output quoting: {_stream_error()}", id="quoted log line"),
        pytest.param(f"note: {_FAIR_USE}\n", id="prose"),
        pytest.param(
            'timestamp=2026-12-30T07:05:59.142Z level=ERROR run=c5e66a9e message="failed to '
            'readResource" error="rate limit reached"\n',
            id="another opencode error",
        ),
    ],
)
def test_other_stderr_lines_never_count_as_a_throttled_lead(line: str) -> None:
    stopped, _elapsed = _read_until_stopped(stdout=[_EARLIER_OUTPUT], stderr=[line])

    assert isinstance(stopped, IdleStreamTimeoutError)


def test_opencode_logs_stay_out_of_the_captured_stderr() -> None:
    handle = _Handle([], [_request_started(), _stream_error(), "plain diagnostic\n"])
    handle.stdout.closed.set()
    handle.returncode = 1

    list(
        read_lines_from_process(
            handle,
            ctx=ProcessReaderCtx(
                config=AgentConfig(cmd="opencode", transport=AgentTransport.OPENCODE),
                policy=TimeoutPolicy(idle_timeout_seconds=300.0, process_monitor_enabled=False),
            ),
            _clock=_ClockThatStartsOnceBothPipesAreRead(handle),
        )
    )

    with pytest.raises(AgentInvocationError) as failed:
        check_process_result(handle, "opencode")

    assert failed.value.stderr == "plain diagnostic\n"


def test_opencode_is_asked_to_report_its_requests_on_stderr() -> None:
    argv = build_command(
        AgentConfig(cmd="opencode", transport=AgentTransport.OPENCODE),
        "PROMPT.md",
        options=BuildCommandOptions(),
    )

    assert "--print-logs" in argv[:-1]
    assert argv[argv.index("--log-level") + 1] == "INFO"
