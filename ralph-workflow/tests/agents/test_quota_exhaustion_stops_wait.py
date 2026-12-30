from __future__ import annotations

import contextlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import AgentInvocationError
from ralph.agents.invoke._process_reader import ProcessLineReader
from ralph.agents.invoke._pty_line_reader import PtyLineReader
from ralph.agents.invoke._quota_exhausted_error import QuotaExhaustedError
from ralph.agents.invoke._types import ProcessReaderCtx
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig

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

    def __init__(self, stdout: object, stderr: object = None) -> None:
        self.pid: int | None = None
        self.stdout = stdout
        self.stderr = stderr
        self.terminate_calls: list[float] = []

    def poll(self) -> int:
        return 0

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


def _policy() -> TimeoutPolicy:
    return TimeoutPolicy(
        idle_timeout_seconds=300.0,
        process_monitor_enabled=False,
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


def _reader_error(reader: ProcessLineReader | PtyLineReader) -> BaseException | None:
    try:
        list(reader.read_lines())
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


@pytest.mark.parametrize("has_private_log", [True, False])
def test_pty_reader_stops_after_quota_is_appended_to_explicit_cli_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_private_log: bool
) -> None:
    home = tmp_path if has_private_log else Path(os.environ["HOME"])
    cli_log = home / ".gemini/antigravity-cli/cli.log"
    cli_log.parent.mkdir(parents=True, exist_ok=True)
    cli_log.write_bytes(b"previous invocation\n")
    master_fd = os.open("/dev/null", os.O_RDONLY)
    reader: PtyLineReader | None = None
    try:
        handle = _PtyHandle(master_fd)
        reader = PtyLineReader(
            handle,
            "agy",
            _agy_ctx(tmp_path, cli_log if has_private_log else None),
            FakeClock(start=0.0),
            extras=None,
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

        monkeypatch.setattr(reader, "_read_thread", read_no_stdout_and_append_quota)
        monkeypatch.setattr(reader, "_transcript_thread", lambda: None)
        monkeypatch.setattr(reader, "_sentinel_thread", lambda: None)
        monkeypatch.setattr(reader, "_completion_evidence_thread", lambda: None)
        monkeypatch.setattr(reader, "_start_thread", start_inline)

        error = _reader_error(reader)

        if not has_private_log:
            assert not isinstance(error, QuotaExhaustedError), error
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
