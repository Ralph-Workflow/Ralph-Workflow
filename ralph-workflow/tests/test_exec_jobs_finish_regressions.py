from __future__ import annotations

import io
import itertools
import threading
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools import ExecJobRegistry, JobResult, JobSnapshot
from ralph.process.manager import ProcessManager, ProcessManagerPolicy
from ralph.testing.fake_process import FakePsutil, ProcessState, ProcessStreams
from ralph.timeout_defaults import EXEC_JOB_ABANDON_S, EXEC_SOFT_REPLY_BUDGET_MS
from tests._fake_process_table import FIRST_FAKE_PID, no_other_processes
from tests.test_exec_jobs import FakePsutilModule, FakeSamplerProc, _ControllableFakePopen

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from ralph.process.manager import SpawnOptions, SyncProcessLike

_CAP = "ProcessExecBounded"
_CAPTURE_BYTES = 65_536
_MARKER = "\n... [{} bytes left out] ...\n"
_HANG_CAP_S = 3.0


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_captured_output_is_never_duplicated": (
        "the mark where output was left out now says how many bytes are missing"
    ),
    "test_abandon_clock_restarts_when_wait_returns": (
        "a jump without samples no longer counts as idle time, so the job is sampled every second"
    ),
    "test_waiting_on_one_job_keeps_the_sessions_other_jobs_alive": (
        "a jump without samples no longer counts as idle time, so the job is sampled every second"
    ),
}


class _HeldPipe(io.BytesIO):
    def __init__(self, payload: bytes) -> None:
        super().__init__()
        self._payload = payload
        self._io_lock = threading.Lock()
        self.parked = threading.Event()
        self.release = threading.Event()
        self.closed_by_owner = threading.Event()

    def read1(self, size: int | None = -1, /) -> bytes:
        with self._io_lock:
            if self._payload:
                cut = len(self._payload) if size is None or size < 0 else size
                chunk, self._payload = self._payload[:cut], self._payload[cut:]
                return chunk
            self.parked.set()
            self.release.wait(timeout=_HANG_CAP_S)
            return b""

    def close(self) -> None:
        with self._io_lock:
            super().close()
        self.closed_by_owner.set()


class _WaitAwareClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial
        self.waiter: threading.Thread | None = None
        self.read_by_waiter = threading.Event()

    def __call__(self) -> float:
        if threading.current_thread() is self.waiter:
            self.read_by_waiter.set()
        return self.now


class _BreakableClock:
    def __init__(self) -> None:
        self.broken = False

    def __call__(self) -> float:
        if self.broken and threading.current_thread() is threading.main_thread():
            raise RuntimeError("the clock is broken")
        return 1000.0


class _StoppableProc(_ControllableFakePopen):
    def __init__(self, pid: int, *, state: ProcessState, streams: ProcessStreams) -> None:
        super().__init__(pid, state=state, streams=streams)
        self.stopped = threading.Event()

    def terminate(self) -> None:
        super().terminate()
        self.stopped.set()


class _Env:
    __test__ = False

    def __init__(
        self,
        *,
        stdout: io.BytesIO | None = None,
        stdouts: Sequence[io.BytesIO] = (),
        clock: Callable[[], float] | None = None,
        spill_dir: Path | None = None,
        reader_drain_timeout_s: float = 1.0,
        ending_job_wait_s: float = _HANG_CAP_S,
    ) -> None:
        self.procs: list[_StoppableProc] = []
        self.ending = threading.Event()
        pids = itertools.count(FIRST_FAKE_PID)
        pipes = iter(stdouts)
        sampler_procs: dict[int, FakeSamplerProc] = {}

        def sync_factory(command: Sequence[str], opts: SpawnOptions) -> SyncProcessLike:
            pid = next(pids)
            proc = _StoppableProc(
                pid=pid,
                state=ProcessState(returncode=None),
                streams=ProcessStreams(stdout=next(pipes, stdout)),
            )
            self.procs.append(proc)
            sampler_procs[pid] = FakeSamplerProc(pid=pid)
            return proc

        def look_for_left_behind(wanted: int, id_of: Callable[[int], int]) -> list[int]:
            self.ending.set()
            return no_other_processes(wanted, id_of)

        pm = ProcessManager(
            policy=ProcessManagerPolicy(default_grace_period_s=0.0),
            sync_process_factory=sync_factory,
            psutil=FakePsutil(),
            pids_with=look_for_left_behind,
        )
        self.registry = ExecJobRegistry(
            process_manager=pm,
            clock=clock if clock is not None else _WaitAwareClock(),
            psutil_module=FakePsutilModule(sampler_procs),
            auto_register_runtime_hooks=False,
            background_sampler=False,
            spill_dir=spill_dir,
            reader_drain_timeout_s=reader_drain_timeout_s,
            ending_job_wait_s=ending_job_wait_s,
        )


def _finish_root(env: _Env, job_id: str) -> None:
    env.procs[-1].finish(0)
    env.registry.step_job(job_id)


def _cancel(env: _Env, job_id: str) -> None:
    env.registry.cancel(job_id, capability=_CAP)


@pytest.mark.timeout_seconds(_HANG_CAP_S + 2.0)
@pytest.mark.parametrize("stop", [_finish_root, _cancel], ids=["root_exit", "cancel"])
def test_detached_grandchild_holding_pipes_does_not_block_job_finish(
    stop: Callable[[_Env, str], None],
) -> None:
    stdout = _HeldPipe(b"parent done\n")
    env = _Env(stdout=stdout, reader_drain_timeout_s=0.05)
    job_id = env.registry.start(
        ["sh", "-c", "setsid sleep 600 & echo parent done"], capability=_CAP
    )
    assert stdout.parked.wait(timeout=_HANG_CAP_S), "reader never drained the payload"

    stopper = threading.Thread(target=stop, args=(env, job_id), daemon=True)
    stopper.start()
    try:
        result = env.registry.wait(job_id, wait_ms=int(_HANG_CAP_S * 1000) // 2, capability=_CAP)
        assert isinstance(result, JobResult)
        assert "parent done" in str(result.output["stdout"])
        assert env.registry.is_running(job_id) is False
        published = env.registry.last_finished_result()
        assert published is not None
        assert published.job_id == job_id
    finally:
        stdout.release.set()
        stopper.join(timeout=_HANG_CAP_S)
    assert not stopper.is_alive()
    assert stdout.closed_by_owner.wait(timeout=_HANG_CAP_S)


def _numbered_lines(total_bytes: int) -> bytes:
    lines = b"".join(b"line %05d\n" % i for i in range(total_bytes // 11 + 1))
    return lines[:total_bytes]


@pytest.mark.parametrize(
    "total_bytes",
    [110_000, 2 * _CAPTURE_BYTES, 2 * _CAPTURE_BYTES + 10, 300_000],
    ids=["between_one_and_two_buffers", "exactly_two_buffers", "just_over", "far_over"],
)
def test_captured_output_is_never_duplicated(total_bytes: int, tmp_path: Path) -> None:
    data = _numbered_lines(total_bytes)
    env = _Env(stdout=io.BytesIO(data), spill_dir=tmp_path)
    job_id = env.registry.start(["emit"], capability=_CAP)
    _finish_root(env, job_id)

    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    stdout = str(result.output["stdout"])
    assert result.output["stdout_bytes"] == total_bytes
    if total_bytes <= 2 * _CAPTURE_BYTES:
        assert stdout == data.decode()
        assert result.output["truncated"] is False
    else:
        marker = _MARKER.format(total_bytes - 2 * _CAPTURE_BYTES)
        expected = data[:_CAPTURE_BYTES].decode() + marker + data[-_CAPTURE_BYTES:].decode()
        assert stdout == expected
        assert result.output["truncated"] is True


class _SlowPipe(io.BytesIO):
    def __init__(self, payload: bytes) -> None:
        super().__init__(payload)
        self._arrival = threading.Event()

    def read1(self, size: int | None = -1, /) -> bytes:
        self._arrival.wait(timeout=0.05)
        return super().read1(size)


def test_output_that_is_still_arriving_is_read_to_its_end(tmp_path: Path) -> None:
    data = _numbered_lines(8 * 8192)
    env = _Env(stdout=_SlowPipe(data), spill_dir=tmp_path, reader_drain_timeout_s=0.3)
    job_id = env.registry.start(["emit"], capability=_CAP)
    _finish_root(env, job_id)

    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    assert result.output["stdout_bytes"] == len(data)


def test_the_end_of_the_session_collects_all_jobs_in_one_time_limit() -> None:
    data = _numbered_lines(20 * 8192)
    pipes = [_SlowPipe(data) for _ in range(4)]
    env = _Env(stdouts=pipes, reader_drain_timeout_s=0.3)
    job_ids = [env.registry.start(["emit"], capability=_CAP) for _ in pipes]

    env.registry.shutdown_all()

    for job_id in job_ids:
        result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
        assert isinstance(result, JobResult)
        assert result.kill_cause == "session_end"
        assert "may be missing" in str(result.output["preview"])


def test_the_end_of_the_session_stops_every_command_before_it_collects_output() -> None:
    pipes = [_HeldPipe(b"") for _ in range(3)]
    env = _Env(stdouts=pipes, reader_drain_timeout_s=_HANG_CAP_S)
    for pipe in pipes:
        env.registry.start(["sleep"], capability=_CAP)
        assert pipe.parked.wait(timeout=_HANG_CAP_S)
    ending = threading.Thread(target=env.registry.shutdown_all, daemon=True)
    ending.start()
    try:
        for proc in env.procs:
            assert proc.stopped.wait(timeout=1.0)
        assert ending.is_alive()
    finally:
        for pipe in pipes:
            pipe.release.set()
        ending.join(timeout=_HANG_CAP_S)
    assert not ending.is_alive()


def test_a_cancel_that_runs_out_of_time_leaves_the_result_to_wait() -> None:
    stdout = _HeldPipe(b"")
    env = _Env(stdout=stdout, reader_drain_timeout_s=_HANG_CAP_S, ending_job_wait_s=0.05)
    job_id = env.registry.start(["emit"], capability=_CAP)
    assert stdout.parked.wait(timeout=_HANG_CAP_S)
    finisher = threading.Thread(target=_finish_root, args=(env, job_id), daemon=True)
    finisher.start()
    assert env.ending.wait(timeout=_HANG_CAP_S)

    early = env.registry.cancel(job_id, capability=_CAP)
    stdout.release.set()
    finisher.join(timeout=_HANG_CAP_S)
    final = env.registry.wait(job_id, wait_ms=0, capability=_CAP)

    assert isinstance(early, JobSnapshot)
    assert early.running
    assert "exec_wait for its result" in early.instruction
    assert isinstance(final, JobResult)
    assert final.returncode == 0
    assert env.registry.cancel(job_id, capability=_CAP) == final


def test_a_job_whose_result_cannot_be_built_still_ends() -> None:
    clock = _BreakableClock()
    env = _Env(stdout=io.BytesIO(b"done\n"), clock=clock)
    job_id = env.registry.start(["emit"], capability=_CAP)
    clock.broken = True
    _cancel(env, job_id)
    clock.broken = False

    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    assert "clock is broken" in str(result.output["preview"])
    assert not env.registry.is_running(job_id)


@pytest.mark.parametrize("ask", ["wait", "cancel"])
def test_no_final_result_before_the_output_is_read(ask: str, tmp_path: Path) -> None:
    stdout = _HeldPipe(b"x" * 100)
    env = _Env(stdout=stdout, spill_dir=tmp_path, reader_drain_timeout_s=0.4)
    job_id = env.registry.start(["emit"], capability=_CAP)
    assert stdout.parked.wait(timeout=_HANG_CAP_S)
    finisher = threading.Thread(target=_finish_root, args=(env, job_id), daemon=True)
    finisher.start()
    assert env.ending.wait(timeout=_HANG_CAP_S)

    result = (
        env.registry.wait(job_id, wait_ms=0, capability=_CAP)
        if ask == "wait"
        else env.registry.cancel(job_id, capability=_CAP)
    )
    stdout.release.set()
    finisher.join(timeout=_HANG_CAP_S)

    assert isinstance(result, JobSnapshot) or "may be missing" in str(result.output["preview"])


@pytest.mark.parametrize("size", [100, 200_000])
def test_output_that_stayed_open_is_not_called_complete(size: int, tmp_path: Path) -> None:
    stdout = _HeldPipe(b"x" * size)
    env = _Env(stdout=stdout, spill_dir=tmp_path, reader_drain_timeout_s=0.05)
    job_id = env.registry.start(["emit"], capability=_CAP)
    assert stdout.parked.wait(timeout=_HANG_CAP_S)
    _finish_root(env, job_id)

    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    stdout.release.set()
    assert isinstance(result, JobResult)
    preview = str(result.output["preview"])
    assert "Complete" not in preview
    assert "may be missing" in preview


@pytest.mark.timeout_seconds(_HANG_CAP_S)
def _advance_sampled(clock: _WaitAwareClock, env: _Env, job_id: str, seconds: float) -> None:
    for _step in range(int(seconds)):
        clock.now += 1.0
        env.registry.step_job(job_id, dt=0.0)


def test_abandon_clock_restarts_when_wait_returns() -> None:
    clock = _WaitAwareClock()
    env = _Env(clock=clock)
    job_id = env.registry.start(["long_build"], timeout_ms=3_600_000, capability=_CAP)

    def soft_reply_wait() -> None:
        env.registry.wait(job_id, wait_ms=300, capability=_CAP)

    waiter = threading.Thread(target=soft_reply_wait)
    clock.waiter = waiter
    waiter.start()
    assert clock.read_by_waiter.wait(timeout=_HANG_CAP_S)
    clock.now += EXEC_SOFT_REPLY_BUDGET_MS / 1000.0
    waiter.join(timeout=_HANG_CAP_S)
    assert not waiter.is_alive()

    _advance_sampled(clock, env, job_id, EXEC_JOB_ABANDON_S - 1.0)
    assert env.registry.is_running(job_id), "job abandoned before the window since the reply"

    _advance_sampled(clock, env, job_id, 2.0)
    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    assert result.kill_cause == "abandoned"


def test_waiting_on_one_job_keeps_the_sessions_other_jobs_alive() -> None:
    clock = _WaitAwareClock()
    env = _Env(clock=clock)
    left_alone = env.registry.start(["matrix"], timeout_ms=3_600_000, capability=_CAP)
    polled = env.registry.start(["trace"], timeout_ms=3_600_000, capability=_CAP)

    for _ in range(4):
        _advance_sampled(clock, env, left_alone, EXEC_JOB_ABANDON_S / 2)
        env.registry.wait(polled, wait_ms=0, capability=_CAP)
    assert env.registry.is_running(left_alone), "job abandoned while its session kept polling"

    _advance_sampled(clock, env, left_alone, EXEC_JOB_ABANDON_S)
    result = env.registry.wait(left_alone, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    assert result.kill_cause == "abandoned"


def test_a_finished_job_is_marked_redelivered_on_every_wait_after_the_first() -> None:
    env = _Env(stdout=io.BytesIO(b"done\n"))
    job_id = env.registry.start(["emit"], capability=_CAP)
    _finish_root(env, job_id)

    first = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    second = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    third = env.registry.wait(job_id, wait_ms=0, capability=_CAP)

    assert isinstance(first, JobResult)
    assert isinstance(second, JobResult)
    assert isinstance(third, JobResult)
    assert first.redelivered is False
    assert second.redelivered is True
    assert third.redelivered is True
    assert second.returncode == first.returncode == 0
