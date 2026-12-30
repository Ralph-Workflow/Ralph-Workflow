from __future__ import annotations

import contextlib
import dataclasses
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from ralph.agents.completion_signals import CompletionSignals
from ralph.agents.execution_state import GenericExecutionStrategy, strategy_for_transport
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    AgentInvocationError,
    AgentRunCtx,
    CompletionCheckOptions,
    check_process_result,
    run_subprocess_and_read_lines,
)
from ralph.agents.invoke._process_reader import ProcessLineReader
from ralph.agents.invoke._pty_line_reader import PtyLineReader
from ralph.agents.invoke._quota_exhausted_error import QuotaExhaustedError
from ralph.agents.invoke._types import ProcessReaderCtx
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.mcp.protocol.env import MCP_RUN_ID_ENV
from ralph.phases.required_artifacts import RequiredArtifact
from tests.fake_handle import _FakeHandle

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_pty_reader_stops_after_quota_is_appended_to_explicit_cli_log": (
        "the error used to quote the end of AGY's log, which can hold tokens; it now carries a "
        "fixed message with the parsed reset time, and the test asserts both that and the absence "
        "of the fake tokens that stand before the refusal"
    ),
}

_LOG_WITH_FAKE_SECRETS = (
    b"Authorization: Bearer ya29.FAKE-ACCESS-0001 refresh_token=1//FAKE-REFRESH-0002\n"
    b"RESOURCE_EXHAUSTED (code 429): quota reached. Resets in 2h54m12s.\n"
)


class _WouldBlockError(BlockingIOError):
    pass


class _QuotaLineThenWouldBlock:
    def __init__(self, line: str) -> None:
        self._line = line
        self._first_read_complete = False
        self.second_read_attempted = False

    def __iter__(self) -> _QuotaLineThenWouldBlock:
        return self

    def __next__(self) -> str:
        if self._first_read_complete:
            self.second_read_attempted = True
            raise _WouldBlockError("reader requested another blocking stdout read")
        self._first_read_complete = True
        return self._line


class _EmptyStdoutWouldBlock:
    def __iter__(self) -> _EmptyStdoutWouldBlock:
        return self

    def __next__(self) -> str:
        raise _WouldBlockError("reader requested another blocking stdout read")


class _ProcessHandle:
    stdin = None

    def __init__(self, stdout: object, stderr: object = None, *, returncode: int = 0) -> None:
        self._returncode = returncode
        self.pid: int | None = None
        self.stdout = stdout
        self.stderr = stderr
        self.terminate_calls: list[float] = []

    def poll(self) -> int:
        return self._returncode

    def terminate(self, *, grace_period_s: float = 0.5, **_kwargs: object) -> None:
        self.terminate_calls.append(grace_period_s)


class _PtyHandle:
    def __init__(self, master_fd: int) -> None:
        self.master_fd = master_fd
        self.pid: int | None = None
        self.terminate_calls: list[float] = []

    def poll(self) -> int:
        return 0

    def terminate(self, *, grace_period_s: float = 0.5, **_kwargs: object) -> None:
        self.terminate_calls.append(grace_period_s)

    def descendant_snapshot(self) -> tuple[int, float | None]:
        return (0, None)


class _CompletedThread:
    def join(self, timeout: float | None = None) -> None:
        del timeout


def _signals(*, delivered: bool) -> CompletionSignals:
    return CompletionSignals(
        explicit_complete=delivered,
        required_artifact_present=delivered,
        artifact_types=(),
        completion_sentinel_present=delivered,
    )


def _policy() -> TimeoutPolicy:
    return TimeoutPolicy(
        idle_timeout_seconds=300.0,
        process_monitor_enabled=False,
    )


def _policy_with_a_short_wait_for_children() -> TimeoutPolicy:
    return dataclasses.replace(
        _policy(), descendant_wait_timeout_seconds=1.0, descendant_wait_poll_seconds=0.01
    )


def _process_ctx(tmp_path: Path) -> ProcessReaderCtx:
    return ProcessReaderCtx(
        config=AgentConfig(cmd="codex", transport=AgentTransport.CODEX),
        policy=_policy(),
        workspace_path=tmp_path,
    )


def _agy_ctx(tmp_path: Path, cli_log_path: Path | None) -> SimpleNamespace:
    return SimpleNamespace(
        config=AgentConfig(cmd="agy", transport=AgentTransport.AGY),
        policy=_policy(),
        monitor=None,
        execution_strategy=None,
        liveness_probe=None,
        waiting_listener=None,
        workspace_path=tmp_path,
        agy_cli_log_path=cli_log_path,
    )


def _everything_it_says(error: QuotaExhaustedError) -> str:
    return f"{error} {error!r} {error.provider_quota_detail} {error.parsed_output}"


def _reader_error(
    reader: ProcessLineReader | PtyLineReader, *, on_line: Callable[[], None] = lambda: None
) -> BaseException | None:
    return _error_of(reader.read_lines(), on_line=on_line)


def _error_of(
    lines: Iterator[str], *, on_line: Callable[[], None] = lambda: None
) -> BaseException | None:
    try:
        for _line in lines:
            on_line()
    except (
        AgentInvocationError,
        KeyboardInterrupt,
        SystemExit,
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
    ) as exc:
        return exc
    return None


def test_process_reader_stops_after_other_agent_quota_line(tmp_path: Path) -> None:
    stdout = _QuotaLineThenWouldBlock("rate limit reached\n")
    reader = ProcessLineReader(
        _ProcessHandle(stdout),
        _process_ctx(tmp_path),
        FakeClock(start=0.0),
    )

    error = _reader_error(reader)

    assert isinstance(error, QuotaExhaustedError), error
    assert "rate limit reached" in str(error)
    assert stdout.second_read_attempted is False


def test_process_reader_ignores_quota_words_inside_echoed_user_prompt(tmp_path: Path) -> None:
    stdout = _QuotaLineThenWouldBlock(
        '{"type":"message_start","message":{"role":"user","content":"quota exhausted"}}\n'
    )
    reader = ProcessLineReader(
        _ProcessHandle(stdout),
        _process_ctx(tmp_path),
        FakeClock(start=0.0),
    )

    error = _reader_error(reader)

    assert not isinstance(error, QuotaExhaustedError), error
    assert stdout.second_read_attempted is True


def test_process_reader_ignores_reordered_user_prompt_event(tmp_path: Path) -> None:
    stdout = _QuotaLineThenWouldBlock(
        '{"role":"user","type":"message_start","content":"RESOURCE_EXHAUSTED"}\n'
    )
    reader = ProcessLineReader(
        _ProcessHandle(stdout),
        _process_ctx(tmp_path),
        FakeClock(start=0.0),
    )

    error = _reader_error(reader)

    assert not isinstance(error, QuotaExhaustedError), error


def test_process_reader_stops_when_quota_is_only_on_stderr(tmp_path: Path) -> None:
    stderr = iter(("RESOURCE_EXHAUSTED (code 429)\n",))
    stdout = _EmptyStdoutWouldBlock()
    reader = ProcessLineReader(
        _ProcessHandle(stdout, stderr),
        _process_ctx(tmp_path),
        FakeClock(start=0.0),
    )

    error = _reader_error(reader)

    assert isinstance(error, QuotaExhaustedError), error
    assert "RESOURCE_EXHAUSTED (code 429)" in str(error)


def test_process_reader_does_not_treat_login_prompt_as_quota(tmp_path: Path) -> None:
    stdout = _QuotaLineThenWouldBlock("Please log in to continue\n")
    reader = ProcessLineReader(
        _ProcessHandle(stdout),
        _process_ctx(tmp_path),
        FakeClock(start=0.0),
    )

    error = _reader_error(reader)

    assert not isinstance(error, QuotaExhaustedError), error


class _StdoutThatLogsAQuotaRefusal:
    def __init__(self, cli_log: Path) -> None:
        self._cli_log = cli_log

    def __iter__(self) -> _StdoutThatLogsAQuotaRefusal:
        return self

    def __next__(self) -> str:
        with self._cli_log.open("ab") as log:
            log.write(_LOG_WITH_FAKE_SECRETS)
        raise StopIteration


def test_process_reader_never_repeats_what_the_agy_log_holds(tmp_path: Path) -> None:
    cli_log = tmp_path / "cli.log"
    cli_log.write_bytes(b"previous invocation\n")
    reader = ProcessLineReader(
        _ProcessHandle(_StdoutThatLogsAQuotaRefusal(cli_log)),
        ProcessReaderCtx(
            config=AgentConfig(cmd="agy", transport=AgentTransport.AGY),
            policy=_policy(),
            workspace_path=tmp_path,
        ),
        FakeClock(start=0.0),
        agy_cli_log=(cli_log, cli_log.stat().st_size),
    )

    error = _reader_error(reader)

    assert isinstance(error, QuotaExhaustedError), error
    assert "quota is exhausted (resets in 2h54m12s)" in str(error)
    assert "FAKE" not in _everything_it_says(error)


class _HandleWhoseChildrenKeepStdoutOpenUntilItIsStopped(_ProcessHandle):
    def __init__(self, stdout: _StdoutThatEndsOnRequest, *, returncode: int = 0) -> None:
        super().__init__(stdout, returncode=returncode)
        self._open_stdout = stdout

    def terminate(self, *, grace_period_s: float = 0.5, **_kwargs: object) -> None:
        super().terminate(grace_period_s=grace_period_s)
        self._open_stdout.end()


class _LogThatIsWrittenRightAfterTheFirstLook(type(Path())):
    def on_first_look(self, write: Callable[[], None]) -> None:
        self._writes = [write]

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        seen = super().stat(follow_symlinks=follow_symlinks)
        if self._writes:
            self._writes.pop()()
        return seen


class _StdoutThatEndsOnRequest:
    def __init__(self, *lines: str) -> None:
        self._lines = list(lines)
        self._reading = threading.Event()
        self._end = threading.Event()

    def __iter__(self) -> _StdoutThatEndsOnRequest:
        return self

    def __next__(self) -> str:
        self._reader = threading.current_thread()
        if self._lines:
            return self._lines.pop()
        self._reading.set()
        self._end.wait(timeout=5.0)
        raise StopIteration

    def end(self) -> None:
        self._end.set()

    def end_and_wait_for_its_reader(self) -> None:
        self._reading.wait(timeout=5.0)
        self.end()
        self._reader.join()


@pytest.mark.parametrize(
    ("delivered", "refused", "expected"),
    [
        pytest.param(False, True, QuotaExhaustedError, id="refused without a result"),
        pytest.param(True, True, type(None), id="refused after the result"),
        pytest.param(False, False, type(None), id="never refused"),
    ],
)
def test_process_reader_looks_for_a_refusal_once_more_when_the_output_ends(
    tmp_path: Path, delivered: bool, refused: bool, expected: type
) -> None:
    (tmp_path / "cli.log").write_bytes(b"previous invocation\n")
    cli_log = _LogThatIsWrittenRightAfterTheFirstLook(tmp_path / "cli.log")
    stdout = _StdoutThatEndsOnRequest()

    def refuse_and_exit() -> None:
        if refused:
            with (tmp_path / "cli.log").open("ab") as log:
                log.write(_LOG_WITH_FAKE_SECRETS)
        stdout.end_and_wait_for_its_reader()

    cli_log.on_first_look(refuse_and_exit)
    reader = ProcessLineReader(
        _ProcessHandle(stdout),
        ProcessReaderCtx(
            config=AgentConfig(cmd="agy", transport=AgentTransport.AGY),
            policy=_policy(),
            workspace_path=tmp_path,
            completion_is_terminal=lambda: delivered,
        ),
        FakeClock(start=0.0),
        agy_cli_log=(cli_log, len(b"previous invocation\n")),
    )

    error = _reader_error(reader)

    assert isinstance(error, expected), error


@pytest.mark.parametrize(
    ("stdout_stays_open", "needs_no_evidence", "returncode", "expected"),
    [
        (False, False, 0, QuotaExhaustedError),
        (False, True, 0, type(None)),
        (True, False, 0, QuotaExhaustedError),
        (True, True, 0, type(None)),
        (True, True, 1, QuotaExhaustedError),
    ],
)
def test_a_refusal_logged_after_the_result_text_follows_the_rule_for_a_clean_exit(
    tmp_path: Path,
    stdout_stays_open: bool,
    needs_no_evidence: bool,
    returncode: int,
    expected: type,
) -> None:
    (tmp_path / "cli.log").write_bytes(b"previous invocation\n")
    cli_log = _LogThatIsWrittenRightAfterTheFirstLook(tmp_path / "cli.log")
    cli_log.on_first_look(lambda: None)
    stdout = _StdoutThatEndsOnRequest("result text\n")
    reader = ProcessLineReader(
        _HandleWhoseChildrenKeepStdoutOpenUntilItIsStopped(stdout, returncode=returncode),
        ProcessReaderCtx(
            config=AgentConfig(cmd="agy", transport=AgentTransport.AGY),
            policy=_policy_with_a_short_wait_for_children(),
            workspace_path=tmp_path,
            exit_zero_needs_no_evidence=needs_no_evidence,
        ),
        FakeClock(start=0.0),
        agy_cli_log=(cli_log, len(b"previous invocation\n")),
    )

    def refuse() -> None:
        with (tmp_path / "cli.log").open("ab") as log:
            log.write(_LOG_WITH_FAKE_SECRETS)
        if not stdout_stays_open:
            stdout.end_and_wait_for_its_reader()

    error = _reader_error(reader, on_line=lambda: cli_log.on_first_look(refuse))

    assert isinstance(error, expected), error


@pytest.mark.parametrize("silent", [False, True])
@pytest.mark.parametrize(
    ("requires_evidence", "artifact_type", "clean_exit_is_enough"),
    [(True, "plan", False), (False, "plan", True), (True, "development_result", True)],
)
@pytest.mark.parametrize("returncode", [0, 1])
def test_the_exit_check_reads_the_log_once_more_where_the_exit_is_no_success(
    tmp_path: Path,
    returncode: int,
    requires_evidence: bool,
    artifact_type: str,
    clean_exit_is_enough: bool,
    silent: bool,
) -> None:
    (tmp_path / "cli.log").write_bytes(_LOG_WITH_FAKE_SECRETS)
    options = CompletionCheckOptions(
        execution_strategy=strategy_for_transport(AgentTransport.AGY),
        workspace_path=tmp_path,
        required_artifact=RequiredArtifact("development", artifact_type, "result", None, None),
        requires_completion_evidence=requires_evidence,
        completion_run_id="run",
        agy_cli_log_path=tmp_path / "cli.log",
    )

    def check() -> None:
        output = [] if silent else ["result text"]
        check_process_result(_FakeHandle(returncode=returncode), "agy", output, options)

    if returncode == 0 and clean_exit_is_enough and not silent:
        check()
        return
    with pytest.raises(AgentInvocationError, match="quota is exhausted") as refused:
        check()
    has_its_own_diagnostic = returncode == 0 and not clean_exit_is_enough and silent
    assert isinstance(refused.value, QuotaExhaustedError) is not has_its_own_diagnostic
    assert refused.value.returncode == returncode
    assert "FAKE" not in f"{refused.value} {refused.value!r} {refused.value.parsed_output}"


class _LaunchedHandle(_ProcessHandle):
    @property
    def returncode(self) -> int:
        return self.poll()

    def __enter__(self) -> _LaunchedHandle:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        return None


@pytest.mark.parametrize(
    ("requires_evidence", "artifact_type", "output", "returncode", "expected"),
    [
        pytest.param(True, "plan", ["result"], 0, QuotaExhaustedError, id="evidence is missing"),
        pytest.param(False, "plan", ["result"], 0, type(None), id="no evidence is asked for"),
        pytest.param(True, "development_result", ["result"], 0, type(None), id="implicit result"),
        pytest.param(False, "plan", [], 0, QuotaExhaustedError, id="it said nothing"),
        pytest.param(False, "plan", ["result"], 1, QuotaExhaustedError, id="it failed"),
    ],
)
def test_a_launched_agent_refused_after_its_output_ended_succeeds_only_where_its_exit_is_enough(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    requires_evidence: bool,
    artifact_type: str,
    output: list[str],
    returncode: int,
    expected: type,
) -> None:
    (tmp_path / "cli.log").write_bytes(b"previous invocation\n")
    cli_log = _LogThatIsWrittenRightAfterTheFirstLook(tmp_path / "cli.log")
    cli_log.on_first_look(lambda: None)
    stdout = _StdoutThatEndsOnRequest(*output)

    def refuse_and_exit() -> None:
        with (tmp_path / "cli.log").open("ab") as log:
            log.write(_LOG_WITH_FAKE_SECRETS)
        stdout.end_and_wait_for_its_reader()

    def spawn(*_args: object) -> _LaunchedHandle:
        if not output:
            cli_log.on_first_look(refuse_and_exit)
        return _LaunchedHandle(stdout, returncode=returncode)

    monkeypatch.setattr(
        "ralph.agents.invoke._process_reader.get_process_manager",
        lambda: SimpleNamespace(spawn=spawn, register_listener=lambda *_args: lambda: None),
    )
    ctx = AgentRunCtx(
        config=AgentConfig(cmd="agy", transport=AgentTransport.AGY),
        show_progress=False,
        extra_env={MCP_RUN_ID_ENV: "run"},
        workspace_path=tmp_path,
        policy=_policy(),
        execution_strategy=strategy_for_transport(AgentTransport.AGY),
        required_artifact=RequiredArtifact("development", artifact_type, "result", None, None),
        requires_completion_evidence=requires_evidence,
        clock=FakeClock(start=0.0),
        agy_cli_log_path=cli_log,
    )

    error = _error_of(
        run_subprocess_and_read_lines(["agy"], ctx),
        on_line=lambda: cli_log.on_first_look(refuse_and_exit),
    )

    assert isinstance(error, expected), error


def test_a_refusal_already_logged_does_not_discard_a_delivered_result(tmp_path: Path) -> None:
    (tmp_path / "cli.log").write_bytes(_LOG_WITH_FAKE_SECRETS)
    reader = ProcessLineReader(
        _ProcessHandle(iter(())),
        ProcessReaderCtx(
            config=AgentConfig(cmd="agy", transport=AgentTransport.AGY),
            policy=_policy(),
            workspace_path=tmp_path,
            completion_is_terminal=lambda: True,
        ),
        FakeClock(start=0.0),
        agy_cli_log=(tmp_path / "cli.log", 0),
    )

    assert _reader_error(reader) is None


def test_process_reader_finds_a_refusal_when_a_child_keeps_the_stdout_of_an_ended_agent_open(
    tmp_path: Path,
) -> None:
    (tmp_path / "cli.log").write_bytes(b"previous invocation\n")
    cli_log = _LogThatIsWrittenRightAfterTheFirstLook(tmp_path / "cli.log")
    stdout = _StdoutThatEndsOnRequest()

    def refuse_while_a_child_still_runs() -> None:
        with (tmp_path / "cli.log").open("ab") as log:
            log.write(_LOG_WITH_FAKE_SECRETS)

    cli_log.on_first_look(refuse_while_a_child_still_runs)
    reader = ProcessLineReader(
        _HandleWhoseChildrenKeepStdoutOpenUntilItIsStopped(stdout),
        ProcessReaderCtx(
            config=AgentConfig(cmd="agy", transport=AgentTransport.AGY),
            policy=_policy_with_a_short_wait_for_children(),
            workspace_path=tmp_path,
        ),
        FakeClock(start=0.0),
        agy_cli_log=(cli_log, len(b"previous invocation\n")),
    )

    error = _reader_error(reader)

    assert isinstance(error, QuotaExhaustedError), error


class _StrategyThatReportsTheEndOfTheStream(GenericExecutionStrategy):
    def __init__(self) -> None:
        super().__init__()
        self.stream_ended = threading.Event()

    def observe_stream_end(self) -> None:
        self.stream_ended.set()


class _HandleWhoseStdoutEndsWhenItIsStopped(_ProcessHandle):
    def __init__(
        self,
        stdout: _StdoutThatEndsOnRequest,
        stderr: object,
        stream_ended: threading.Event,
        *,
        returncode: int = 0,
    ) -> None:
        super().__init__(stdout, stderr, returncode=returncode)
        self._ending_stdout = stdout
        self._stream_ended = stream_ended

    def terminate(self, *, grace_period_s: float = 0.5, **_kwargs: object) -> None:
        super().terminate(grace_period_s=grace_period_s)
        self._ending_stdout.end_and_wait_for_its_reader()
        self._stream_ended.wait(timeout=0.2)


def test_a_refusal_on_stderr_is_not_lost_when_stopping_the_agent_ends_its_stdout(
    tmp_path: Path,
) -> None:
    strategy = _StrategyThatReportsTheEndOfTheStream()
    handle = _HandleWhoseStdoutEndsWhenItIsStopped(
        _StdoutThatEndsOnRequest(),
        iter(("RESOURCE_EXHAUSTED (code 429)\n",)),
        strategy.stream_ended,
    )
    ctx = dataclasses.replace(_process_ctx(tmp_path), execution_strategy=strategy)

    error = _reader_error(ProcessLineReader(handle, ctx, FakeClock(start=0.0)))

    assert isinstance(error, QuotaExhaustedError), error


@pytest.mark.parametrize(("returncode", "expected"), [(-15, QuotaExhaustedError), (0, type(None))])
def test_a_refusal_that_met_a_clean_exit_counts_only_if_it_stopped_the_agent(
    tmp_path: Path, returncode: int, expected: type
) -> None:
    strategy = _StrategyThatReportsTheEndOfTheStream()
    handle = _HandleWhoseStdoutEndsWhenItIsStopped(
        _StdoutThatEndsOnRequest("result text\n"),
        iter(("RESOURCE_EXHAUSTED (code 429)\n",)),
        strategy.stream_ended,
        returncode=returncode,
    )
    ctx = dataclasses.replace(
        _process_ctx(tmp_path), execution_strategy=strategy, exit_zero_needs_no_evidence=True
    )

    error = _reader_error(ProcessLineReader(handle, ctx, FakeClock(start=0.0)))

    assert isinstance(error, expected), error


class _StderrReadAfterStdoutEnded:
    def __init__(self, stream_ended: threading.Event) -> None:
        self._stream_ended = stream_ended
        self._lines = ["RESOURCE_EXHAUSTED (code 429)\n"]

    def __iter__(self) -> _StderrReadAfterStdoutEnded:
        return self

    def __next__(self) -> str:
        self._stream_ended.wait(timeout=0.2)
        if not self._lines:
            raise StopIteration
        return self._lines.pop()


def test_a_refusal_on_stderr_is_not_lost_when_stdout_ends_first(tmp_path: Path) -> None:
    strategy = _StrategyThatReportsTheEndOfTheStream()
    handle = _ProcessHandle(iter(()), _StderrReadAfterStdoutEnded(strategy.stream_ended))
    ctx = dataclasses.replace(_process_ctx(tmp_path), execution_strategy=strategy)

    error = _reader_error(ProcessLineReader(handle, ctx, FakeClock(start=0.0)))

    assert isinstance(error, QuotaExhaustedError), error


def test_process_reader_without_a_private_log_reads_none(tmp_path: Path) -> None:
    operator_log = Path(os.environ["HOME"]) / ".gemini/antigravity-cli/cli.log"
    operator_log.parent.mkdir(parents=True, exist_ok=True)
    reader = ProcessLineReader(
        _ProcessHandle(_StdoutThatLogsAQuotaRefusal(operator_log)),
        ProcessReaderCtx(
            config=AgentConfig(cmd="agy", transport=AgentTransport.AGY),
            policy=_policy(),
            workspace_path=tmp_path,
        ),
        FakeClock(start=0.0),
    )

    error = _reader_error(reader)

    assert operator_log.read_bytes() == _LOG_WITH_FAKE_SECRETS
    assert not isinstance(error, QuotaExhaustedError), error


@pytest.mark.parametrize("requires_evidence", [True, False])
@pytest.mark.parametrize("delivered", [False, True])
@pytest.mark.parametrize("has_private_log", [True, False])
@pytest.mark.parametrize("arrives", ["before the first look", "right after the first look"])
def test_pty_reader_stops_after_quota_is_appended_to_explicit_cli_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    has_private_log: bool,
    arrives: str,
    delivered: bool,
    requires_evidence: bool,
) -> None:
    home = tmp_path if has_private_log else Path(os.environ["HOME"])
    cli_log = home / ".gemini/antigravity-cli/cli.log"
    cli_log.parent.mkdir(parents=True, exist_ok=True)
    cli_log.write_bytes(b"previous invocation\n")
    watched_log = _LogThatIsWrittenRightAfterTheFirstLook(cli_log)
    master_fd = os.open("/dev/null", os.O_RDONLY)
    reader: PtyLineReader | None = None
    try:
        handle = _PtyHandle(master_fd)
        ctx = _agy_ctx(tmp_path, cli_log if has_private_log else None)
        signals = _signals(delivered=delivered)
        ctx.requires_completion_evidence = requires_evidence
        ctx.extra_env = {MCP_RUN_ID_ENV: "run"}
        ctx.evaluate_completion_fn = lambda *_args, **_kwargs: signals
        reader = PtyLineReader(
            handle,
            "agy",
            ctx,
            FakeClock(start=0.0),
            extras=None,
            agy_cli_log=(watched_log, cli_log.stat().st_size) if has_private_log else None,
        )

        def read_no_stdout_and_append_quota() -> None:
            cli_log.write_bytes(
                b"previous invocation\n" + _LOG_WITH_FAKE_SECRETS,
            )
            with reader._lines_lock:
                reader._reader_done[0] = True
            reader._lines_event.set()

        def start_inline(target: object) -> _CompletedThread:
            assert callable(target)
            target()
            return _CompletedThread()

        def the_refusal_follows_the_first_look() -> None:
            watched_log.on_first_look(read_no_stdout_and_append_quota)

        late = has_private_log and arrives == "right after the first look"
        watched_log.on_first_look(lambda: None)
        monkeypatch.setattr(
            reader,
            "_read_thread",
            the_refusal_follows_the_first_look if late else read_no_stdout_and_append_quota,
        )
        monkeypatch.setattr(reader, "_transcript_thread", lambda: None)
        monkeypatch.setattr(reader, "_sentinel_thread", lambda: None)
        monkeypatch.setattr(reader, "_completion_evidence_thread", lambda: None)
        monkeypatch.setattr(reader, "_start_thread", start_inline)

        error = _reader_error(reader)

        if not has_private_log:
            assert not isinstance(error, QuotaExhaustedError), error
            return
        if delivered or (late and not requires_evidence):
            assert error is None, error
            return
        assert isinstance(error, QuotaExhaustedError), error
        assert "quota is exhausted (resets in 2h54m12s)" in str(error)
        assert "FAKE" not in _everything_it_says(error)
        assert handle.terminate_calls == [0.5]
    finally:
        if reader is not None:
            with contextlib.suppress(OSError):
                os.close(reader._input_writer_fd)
            with contextlib.suppress(OSError):
                os.close(reader._read_fd)
        os.close(master_fd)
