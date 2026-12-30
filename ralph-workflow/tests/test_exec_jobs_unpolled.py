from __future__ import annotations

import io

import ralph.timeout_defaults as td
from ralph.mcp.tools import JobResult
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
    job_id = env.registry.start(
        ["server"], timeout_ms=_STALL_MS, max_runtime_ms=14_400_000, capability=_CAP
    )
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
    for _step in range(4):
        clock.advance(61.0)
        env.registry.step_job(job_id)

    result = env.registry.wait(job_id, wait_ms=0, capability=_CAP)

    assert isinstance(result, JobResult)
    assert result.kill_cause == "abandoned"
    assert "41 of 60 tests passed" in str(result.output)
