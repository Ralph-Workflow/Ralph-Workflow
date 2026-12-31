from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

import psutil
import pytest

from ralph.process.manager import default_liveness_config
from tests.test_exec_jobs import FakeSamplerProc, _TestEnv

_CAPABILITY = "ProcessExecBounded"
_SAMPLE_S = 2


class _TimesWithEndedChildren(NamedTuple):
    user: float
    system: float
    children_user: float
    children_system: float


@dataclass
class _Process(FakeSamplerProc):
    ended_children_cpu: float = 0.0
    vanished: bool = False

    def cpu_times(self) -> _TimesWithEndedChildren:
        if self.vanished:
            raise psutil.NoSuchProcess(self.pid)
        return _TimesWithEndedChildren(
            user=self.user_cpu,
            system=self.system_cpu,
            children_user=self.ended_children_cpu * 0.75,
            children_system=self.ended_children_cpu * 0.25,
        )


class _ShellJob:
    def __init__(self) -> None:
        self.env = _TestEnv(liveness_config=default_liveness_config())
        self.job_id = self.env.registry.start(
            ["sh", "steps.sh"], max_runtime_ms=600_000, capability=_CAPABILITY
        )
        (pid,) = self.env.sampler_procs
        self.shell = _Process(pid=pid)
        self.env.sampler_procs[pid] = self.shell

    def runs_for(self, seconds: int, *, ended_cpu: float = 0.0, new_children: bool = False) -> bool:
        for elapsed in range(_SAMPLE_S, seconds + 1, _SAMPLE_S):
            self.env.clock.advance(_SAMPLE_S)
            self.shell.ended_children_cpu += ended_cpu * _SAMPLE_S
            if new_children:
                self.shell.child_procs = [_Process(pid=self.shell.pid + 1000 + elapsed)]
            self.env.registry.step_job(self.job_id)
            if elapsed % 40 == 0:
                self.env.registry.wait(self.job_id, wait_ms=0, capability=_CAPABILITY)
        return self.env.registry.is_running(self.job_id)

    def is_extended(self) -> bool:
        said = self.env.registry.extend(
            self.job_id, max_runtime_ms=1_200_000, capability=_CAPABILITY
        )
        assert said is not None
        return said.startswith("Extended")


@pytest.mark.parametrize("new_children", [True, False])
def test_a_job_of_short_busy_steps_is_extended(new_children: bool) -> None:
    job = _ShellJob()

    assert job.runs_for(400, ended_cpu=0.9, new_children=new_children)
    assert job.is_extended()


@pytest.mark.parametrize("fork_cost", [0.002, 0.03])
def test_a_loop_that_sleeps_until_a_lock_is_free_is_not_extended(fork_cost: float) -> None:
    job = _ShellJob()

    assert job.runs_for(400, ended_cpu=fork_cost, new_children=True)
    assert not job.is_extended()


@pytest.mark.parametrize("vanishes_during_a_sample", [False, True])
def test_the_end_of_a_long_idle_child_is_no_work(vanishes_during_a_sample: bool) -> None:
    job = _ShellJob()
    child = _Process(pid=job.shell.pid + 1)
    job.shell.child_procs = [child]
    assert job.runs_for(20)
    child.user_cpu = 100.0
    assert job.runs_for(280)

    if vanishes_during_a_sample:
        child.vanished = True
        assert job.runs_for(_SAMPLE_S)
    job.shell.child_procs = []
    job.shell.ended_children_cpu = 100.0

    assert job.runs_for(60)
    assert not job.is_extended()


def test_a_process_missing_from_one_sample_is_no_work_when_it_is_back() -> None:
    job = _ShellJob()
    child = _Process(pid=job.shell.pid + 1, ended_children_cpu=100.0)
    job.shell.child_procs = [child]
    assert job.runs_for(300)

    job.shell.child_procs = []
    assert job.runs_for(_SAMPLE_S)
    job.shell.child_procs = [child]

    assert job.runs_for(60)
    assert not job.is_extended()


def test_work_counts_again_after_a_process_has_left_the_job() -> None:
    job = _ShellJob()
    job.shell.child_procs = [_Process(pid=job.shell.pid + 1, ended_children_cpu=1000.0)]
    assert job.runs_for(300)

    job.shell.child_procs = []

    assert job.runs_for(100, ended_cpu=0.9)
    assert job.is_extended()
