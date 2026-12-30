from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

from ralph.mcp.tools import ExecJobRegistry, JobResult, JobSnapshot
from ralph.process.manager import LivenessConfig, ProcessManagerPolicy
from ralph.testing.fake_process import FakePopen, FakePsutil, ProcessState
from tests._fake_process_table import FIRST_FAKE_PID
from tests.test_exec_jobs import (
    FakeClock,
    FakePsutilModule,
    FakeSamplerProc,
    TrackingProcessManager,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.process.manager import SpawnOptions, SyncProcessLike

_CAPABILITY = "ProcessExecBounded"
_STALL_WINDOW_MS = 1500
_STARVED_GAP_S = 1.9


class _StarvedSamplerEnv:
    __test__ = False

    def __init__(self) -> None:
        self.clock = FakeClock(1000.0)
        self.sampler_procs: dict[int, FakeSamplerProc] = {}
        pids = itertools.count(FIRST_FAKE_PID)

        def spawn(command: Sequence[str], opts: SpawnOptions) -> SyncProcessLike:
            del command, opts
            pid = next(pids)
            self.sampler_procs[pid] = FakeSamplerProc(pid=pid)
            return FakePopen(pid=pid, state=ProcessState(returncode=None))

        self.registry = ExecJobRegistry(
            process_manager=TrackingProcessManager(
                policy=ProcessManagerPolicy(default_grace_period_s=0.0),
                sync_process_factory=spawn,
                psutil=FakePsutil(),
            ),
            clock=self.clock,
            liveness_config=LivenessConfig(
                output_recent_min_s=10.0,
                output_recent_max_s=60.0,
                cpu_busy_min=0.02,
                cpu_busy_max=0.20,
                io_kbps_inactive=4.0,
                io_kbps_active=64.0,
                tree_active_threshold=1,
                repetitive_max=0.1,
                repetitive_min=0.5,
                awake_per_s_inactive=0.1,
                awake_per_s_active=2.0,
                stall_theta=0.5,
                evidence_window_s=1.0,
            ),
            psutil_module=FakePsutilModule(self.sampler_procs),
            auto_register_runtime_hooks=False,
            background_sampler=False,
        )

    def start(self, command: str) -> str:
        return self.registry.start([command], timeout_ms=_STALL_WINDOW_MS, capability=_CAPABILITY)

    def starved_step(self, job_id: str, *, cpu_s: float, wakeups: int) -> None:
        sampler_proc = next(iter(self.sampler_procs.values()))
        self.clock.advance(_STARVED_GAP_S)
        sampler_proc.user_cpu += cpu_s
        sampler_proc.voluntary_ctx += wakeups
        self.registry.wait(job_id, wait_ms=0, capability=_CAPABILITY)
        self.registry.step_job(job_id)

    def observe(self, job_id: str) -> JobSnapshot | JobResult:
        return self.registry.wait(job_id, wait_ms=0, capability=_CAPABILITY)


def test_a_busy_job_is_not_killed_when_the_sampler_is_starved_past_the_window() -> None:
    env = _StarvedSamplerEnv()
    job_id = env.start("busy_writer")

    for _ in range(5):
        env.starved_step(job_id, cpu_s=0.5 * _STARVED_GAP_S, wakeups=38)
        snapshot = env.observe(job_id)
        assert isinstance(snapshot, JobSnapshot), "a busy job was killed while unobserved"

    assert snapshot.verdict is not None
    assert snapshot.verdict.signals["cpu_ratio"] is not None
    assert snapshot.verdict.signals["voluntary_ctx_per_s"] is not None
    assert snapshot.verdict.pressure == 0.0


def test_a_step_that_measured_nothing_adds_no_stall_pressure() -> None:
    env = _StarvedSamplerEnv()
    job_id = env.start("slow_to_be_sampled")

    env.starved_step(job_id, cpu_s=0.0, wakeups=0)

    snapshot = env.observe(job_id)
    assert isinstance(snapshot, JobSnapshot)
    assert snapshot.verdict is not None
    assert snapshot.verdict.signals["cpu_ratio"] is None
    assert snapshot.verdict.pressure == 0.0


def test_an_idle_job_is_still_killed_as_stalled_when_sampled_rarely() -> None:
    env = _StarvedSamplerEnv()
    job_id = env.start("sleep")

    for _ in range(4):
        env.starved_step(job_id, cpu_s=0.0, wakeups=0)

    result = env.observe(job_id)
    assert isinstance(result, JobResult)
    assert result.kill_cause == "stalled"
