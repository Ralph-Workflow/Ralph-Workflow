from __future__ import annotations

import io
import logging
import threading

import pytest

import ralph.timeout_defaults as td
from ralph.mcp.tools import ExecJobError, JobResult
from tests.test_exec_jobs import FakeClock, _TestEnv
from tests.test_exec_jobs_finish_regressions import _Env

_CAP = "ProcessExecBounded"
_STALL_MS = 3_600_000


def _run_unpolled(
    env: _TestEnv, job_id: str, seconds: float, *, cpu_per_s: float = 0.0, step_s: float = 5.0
) -> None:
    sampled = next(reversed(env.sampler_procs.values()))
    elapsed = 0.0
    while elapsed < seconds and env.registry.is_running(job_id):
        env.clock.advance(step_s)
        elapsed += step_s
        sampled.user_cpu += cpu_per_s * step_s
        sampled.write_bytes += int(cpu_per_s * step_s * 1_000_000)
        env.registry.step_job(job_id)


def test_a_working_job_outlives_the_silence_of_its_owner_until_its_own_limit() -> None:
    env = _TestEnv()
    job_id = env.registry.start(
        ["godot"], timeout_ms=_STALL_MS, max_runtime_ms=1_800_000, capability=_CAP
    )

    _run_unpolled(env, job_id, 1_700.0, cpu_per_s=0.9)
    assert env.registry.is_running(job_id)

    _run_unpolled(env, job_id, 200.0, cpu_per_s=0.9)
    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    assert result.kill_cause == "hard_cap"


def test_an_unpolled_job_that_stops_working_is_abandoned() -> None:
    env = _TestEnv()
    job_id = env.registry.start(["server"], timeout_ms=_STALL_MS, capability=_CAP)
    _run_unpolled(env, job_id, 600.0, cpu_per_s=0.9)
    assert env.registry.is_running(job_id)

    _run_unpolled(env, job_id, td.EXEC_JOB_ABANDON_S - 10.0)
    assert env.registry.is_running(job_id)

    _run_unpolled(env, job_id, 60.0)
    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    assert result.kill_cause == "abandoned"


def test_a_forgotten_job_without_a_declared_limit_ends_even_if_it_works_forever() -> None:
    env = _TestEnv()
    job_id = env.registry.start(["yes"], timeout_ms=_STALL_MS, capability=_CAP)

    _run_unpolled(env, job_id, td.EXEC_JOB_UNPOLLED_MAX_S - 10.0, cpu_per_s=0.9)
    assert env.registry.is_running(job_id)
    env.registry.wait(job_id, wait_ms=0, capability=_CAP)

    _run_unpolled(env, job_id, td.EXEC_JOB_UNPOLLED_MAX_S - 10.0, cpu_per_s=0.9)
    assert env.registry.is_running(job_id), "a poll restarts the limit"

    _run_unpolled(env, job_id, 20.0, cpu_per_s=0.9)
    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    assert result.kill_cause == "abandoned"


def test_the_output_of_an_abandoned_job_can_still_be_read() -> None:
    clock = FakeClock(1000.0)
    env = _Env(stdout=io.BytesIO(b"41 of 60 tests passed\n"), clock=clock)
    job_id = env.registry.start(["tests"], timeout_ms=_STALL_MS, capability=_CAP)
    for _step in range(25):
        clock.advance(10.0)
        env.registry.step_job(job_id)

    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)

    assert isinstance(result, JobResult)
    assert result.kill_cause == "abandoned"
    assert "41 of 60 tests passed" in str(result.output)


def test_a_job_with_a_declared_limit_may_wait_its_turn_unpolled() -> None:
    env = _TestEnv()
    job_id = env.registry.start(
        ["wait-for-a-slot"], timeout_ms=_STALL_MS, max_runtime_ms=14_400_000, capability=_CAP
    )

    _run_unpolled(env, job_id, td.EXEC_JOB_UNPOLLED_MAX_S - 10.0)
    assert env.registry.is_running(job_id)

    _run_unpolled(env, job_id, 20.0)
    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    assert result.kill_cause == "abandoned"


def _start_waiting_jobs(env: _TestEnv) -> list[str]:
    jobs: list[str] = []
    for _slot in range(td.EXEC_MAX_RUNNING_JOBS):
        env.clock.advance(1.0)
        jobs.append(
            env.registry.start(
                ["wait-for-a-slot"],
                timeout_ms=_STALL_MS,
                max_runtime_ms=14_400_000,
                capability=_CAP,
            )
        )
    return jobs


def _leave_idle(env: _TestEnv, jobs: list[str]) -> None:
    for _step in range(int(td.EXEC_JOB_ABANDON_S / 10.0)):
        env.clock.advance(10.0)
        for job_id in jobs:
            env.registry.step_job(job_id)


def test_a_new_command_takes_the_slot_of_the_job_that_was_idle_longest() -> None:
    env = _TestEnv()
    jobs = _start_waiting_jobs(env)
    _leave_idle(env, jobs)

    started = env.registry.start(["more"], capability=_CAP)

    assert env.registry.is_running(started)
    assert [env.registry.is_running(job_id) for job_id in jobs] == [False, True, True, True]
    stopped = env.registry.wait(jobs[0], wait_ms=0, capability=_CAP)
    assert isinstance(stopped, JobResult)
    assert stopped.kill_cause == "abandoned"


def test_a_new_command_never_takes_the_slot_of_a_polled_or_working_job() -> None:
    env = _TestEnv()
    jobs = _start_waiting_jobs(env)
    _leave_idle(env, jobs)
    env.registry.wait(jobs[0], wait_ms=0, capability=_CAP)

    with pytest.raises(ExecJobError, match="Running job limit exceeded"):
        env.registry.start(["more"], capability=_CAP)

    for _step in range(int(td.EXEC_JOB_ABANDON_S / 5.0) + 1):
        env.clock.advance(5.0)
        for proc in env.sampler_procs.values():
            proc.user_cpu += 4.5
            proc.write_bytes += 5_000_000
        for job_id in jobs:
            env.registry.step_job(job_id)

    with pytest.raises(ExecJobError, match="Running job limit exceeded"):
        env.registry.start(["more"], capability=_CAP)
    assert all(env.registry.is_running(job_id) for job_id in jobs)


def test_time_in_which_nobody_sampled_a_job_is_not_idle_time() -> None:
    env = _TestEnv()
    jobs = _start_waiting_jobs(env)
    env.clock.advance(td.EXEC_JOB_UNPOLLED_MAX_S)

    with pytest.raises(ExecJobError, match="Running job limit exceeded"):
        env.registry.start(["more"], capability=_CAP)

    for job_id in jobs:
        env.registry.step_job(job_id)
    assert all(env.registry.is_running(job_id) for job_id in jobs)


@pytest.mark.parametrize("by_new_command", [True, False])
def test_a_poll_that_arrives_just_before_the_stop_saves_the_job(
    monkeypatch: pytest.MonkeyPatch, by_new_command: bool
) -> None:
    env = _TestEnv()
    jobs = _start_waiting_jobs(env)
    _leave_idle(env, jobs)
    stopping: list[str] = []

    class _PollAtTheStop(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "stopped as abandoned" in record.getMessage():
                stopping.append(record.getMessage())
                env.registry.wait(jobs[1], wait_ms=0, capability=_CAP)

    log = logging.getLogger("ralph.mcp.tools._exec_jobs")
    monkeypatch.setattr(log, "handlers", [_PollAtTheStop()])
    monkeypatch.setattr(log, "disabled", False)
    monkeypatch.setattr(log, "isEnabledFor", lambda _level: True)
    if by_new_command:
        with pytest.raises(ExecJobError, match="Running job limit exceeded"):
            env.registry.start(["more"], capability=_CAP)
    else:
        _run_unpolled(env, jobs[0], td.EXEC_JOB_UNPOLLED_MAX_S - td.EXEC_JOB_ABANDON_S)

    assert len(stopping) == 1
    assert all(env.registry.is_running(job_id) for job_id in jobs)


def test_a_new_command_waits_for_a_job_that_is_already_ending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _TestEnv()
    jobs = _start_waiting_jobs(env)
    _leave_idle(env, jobs)
    ending, ended = threading.Event(), threading.Event()

    def slow_cleanup(*_args: object) -> None:
        ending.set()
        ended.wait(timeout=2.0)

    monkeypatch.setattr(env.pm, "cleanup_orphans", slow_cleanup)
    cancel = threading.Thread(
        target=env.registry.cancel, args=(jobs[3],), kwargs={"capability": _CAP}
    )
    started: list[str] = []
    start = threading.Thread(
        target=lambda: started.append(env.registry.start(["more"], capability=_CAP))
    )
    cancel.start()
    assert ending.wait(timeout=2.0)
    start.start()
    start.join(timeout=0.1)
    ended.set()
    start.join(timeout=2.0)
    cancel.join(timeout=2.0)

    assert [env.registry.is_running(job_id) for job_id in [*jobs, *started]] == [
        True,
        True,
        True,
        False,
        True,
    ]


@pytest.mark.parametrize(
    ("declared", "polled_s", "expected"),
    [(14_400_000, 600.0, None), (None, 600.0, "stalled"), (14_400_000, 0.0, "stalled")],
)
def test_a_polled_job_with_a_declared_limit_may_look_stuck(
    declared: int | None, polled_s: float, expected: str | None
) -> None:
    env = _TestEnv()
    job_id = env.registry.start(
        ["wait-for-a-slot"], timeout_ms=90_000, max_runtime_ms=declared, capability=_CAP
    )
    for _step in range(int(polled_s / 40.0)):
        _run_unpolled(env, job_id, 40.0)
        env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    if not polled_s:
        _run_unpolled(env, job_id, td.EXEC_JOB_ABANDON_S + 100.0)

    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert (result.kill_cause if isinstance(result, JobResult) else None) == expected


def test_the_stall_window_of_a_polled_job_starts_when_polling_stops() -> None:
    env = _TestEnv()
    job_id = env.registry.start(
        ["wait-for-a-slot"], timeout_ms=90_000, max_runtime_ms=14_400_000, capability=_CAP
    )
    for _step in range(10):
        _run_unpolled(env, job_id, 40.0)
        env.registry.wait(job_id, wait_ms=0, capability=_CAP)

    _run_unpolled(env, job_id, td.EXEC_JOB_ABANDON_S + 80.0)
    assert env.registry.is_running(job_id)
    _run_unpolled(env, job_id, 20.0)
    assert not env.registry.is_running(job_id)


def _start_job_that_looks_stuck(env: _TestEnv) -> str:
    return env.registry.start(
        ["wait-for-a-slot"], timeout_ms=60_000, max_runtime_ms=14_400_000, capability=_CAP
    )


def test_a_sampler_gap_charges_only_the_time_after_the_polling_grace() -> None:
    env = _TestEnv()
    job_id = _start_job_that_looks_stuck(env)
    _run_unpolled(env, job_id, 10.0)
    env.clock.advance(70.0)
    env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    env.clock.advance(td.EXEC_JOB_ABANDON_S + 1.0)

    env.registry.step_job(job_id)
    assert env.registry.is_running(job_id)

    _run_unpolled(env, job_id, 50.0)
    assert env.registry.is_running(job_id)
    _run_unpolled(env, job_id, 10.0)
    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    assert result.kill_cause == "stalled"


def test_a_poll_just_before_the_stalled_stop_saves_the_job_for_a_full_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _TestEnv()
    job_id = _start_job_that_looks_stuck(env)
    _run_unpolled(env, job_id, td.EXEC_JOB_ABANDON_S + 55.0)

    class _PollAfterTheSample(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "sample:" in record.getMessage():
                env.registry.wait(job_id, wait_ms=0, capability=_CAP)

    log = logging.getLogger("ralph.mcp.tools._exec_jobs")
    with monkeypatch.context() as patched:
        patched.setattr(log, "handlers", [_PollAfterTheSample()])
        patched.setattr(log, "disabled", False)
        patched.setattr(log, "isEnabledFor", lambda _level: True)
        _run_unpolled(env, job_id, 5.0)
    assert env.registry.is_running(job_id)

    _run_unpolled(env, job_id, td.EXEC_JOB_ABANDON_S + 55.0)
    assert env.registry.is_running(job_id)
    _run_unpolled(env, job_id, 10.0)
    assert not env.registry.is_running(job_id)


def _run_waking(
    env: _TestEnv, job_id: str, seconds: float, *, polled_every_s: float | None = None
) -> str | None:
    sampled = next(reversed(env.sampler_procs.values()))
    polled_at = env.clock()
    ends_at = env.clock() + seconds
    while env.clock() < ends_at and env.registry.is_running(job_id):
        env.clock.advance(5.0)
        sampled.voluntary_ctx += 50
        env.registry.step_job(job_id)
        if polled_every_s is not None and env.clock() - polled_at >= polled_every_s:
            polled_at = env.clock()
            env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    if env.registry.is_running(job_id):
        return None
    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)
    assert isinstance(result, JobResult)
    return result.kill_cause


def _start_waking_job(env: _TestEnv, declared: int | None = 3_000_000) -> str:
    return env.registry.start(
        ["wait-for-a-slot"], timeout_ms=60_000, max_runtime_ms=declared, capability=_CAP
    )


def test_a_polled_job_that_only_wakes_up_runs_until_its_own_limit() -> None:
    env = _TestEnv()
    job_id = _start_waking_job(env)

    assert _run_waking(env, job_id, 2_900.0, polled_every_s=100.0) is None
    assert _run_waking(env, job_id, 200.0, polled_every_s=100.0) == "hard_cap"


def test_a_job_that_only_wakes_up_ends_once_nobody_polls_it() -> None:
    env = _TestEnv()
    job_id = _start_waking_job(env)
    assert _run_waking(env, job_id, 1_000.0, polled_every_s=100.0) is None

    grace_and_window_s = td.EXEC_JOB_ABANDON_S + td.EXEC_NO_PROGRESS_WINDOW_S
    assert _run_waking(env, job_id, grace_and_window_s - 10.0) is None
    assert _run_waking(env, job_id, 20.0) == "no_progress"


def test_a_polled_waking_job_without_a_declared_limit_still_ends_after_the_window() -> None:
    env = _TestEnv()
    job_id = _start_waking_job(env, declared=None)

    ended = _run_waking(env, job_id, td.EXEC_NO_PROGRESS_WINDOW_S + 50.0, polled_every_s=100.0)

    assert ended == "no_progress"


def test_a_poll_just_before_the_no_progress_stop_saves_the_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = _TestEnv()
    job_id = _start_waking_job(env)
    grace_and_window_s = td.EXEC_JOB_ABANDON_S + td.EXEC_NO_PROGRESS_WINDOW_S
    assert _run_waking(env, job_id, grace_and_window_s - 5.0) is None

    class _PollAfterTheSample(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "sample:" in record.getMessage():
                env.registry.wait(job_id, wait_ms=0, capability=_CAP)

    log = logging.getLogger("ralph.mcp.tools._exec_jobs")
    with monkeypatch.context() as patched:
        patched.setattr(log, "handlers", [_PollAfterTheSample()])
        patched.setattr(log, "disabled", False)
        patched.setattr(log, "isEnabledFor", lambda _level: True)
        assert _run_waking(env, job_id, 5.0) is None

    assert _run_waking(env, job_id, grace_and_window_s - 10.0) is None
