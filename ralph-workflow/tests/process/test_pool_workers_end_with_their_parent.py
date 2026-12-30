from __future__ import annotations

import os
import subprocess
import sys
from functools import partial

import psutil
import pytest

from ralph.process.parent_bound_pool import parent_bound_pool

pytestmark = [
    pytest.mark.subprocess_e2e,
    pytest.mark.timeout_seconds(10),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals only"),
]

_WORKERS = 3
_HOST_SCRIPT = """
import multiprocessing, sys, time
from ralph.process.parent_bound_pool import parent_bound_pool

if __name__ == "__main__":
    context = multiprocessing.get_context(sys.argv[1])
    with parent_bound_pool(3, mp_context=context) as pool:
        for _ in range(3):
            pool.submit(time.sleep, 60)
        while len(multiprocessing.active_children()) < 3:
            time.sleep(0.01)
        print(*(worker.pid for worker in multiprocessing.active_children()), flush=True)
        time.sleep(60)
"""


@pytest.mark.parametrize("start_method", ["fork", "spawn", "forkserver"])
def test_workers_end_when_their_parent_is_killed(start_method: str) -> None:
    host = subprocess.Popen(
        [sys.executable, "-c", _HOST_SCRIPT, start_method],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert host.stdout is not None
    workers = [psutil.Process(int(pid)) for pid in host.stdout.readline().split()]
    try:
        assert len(workers) == _WORKERS
        host.kill()
        host.wait(timeout=5)
        _gone, alive = psutil.wait_procs(workers, timeout=3)
        assert alive == []
    finally:
        host.kill()
        host.stdout.close()
        for worker in workers:
            if worker.is_running():
                worker.kill()


def _remember(value: int) -> None:
    os.environ["PARENT_BOUND_POOL_VALUE"] = str(value)


def _remembered(_index: int) -> str:
    return os.environ["PARENT_BOUND_POOL_VALUE"]


def test_the_pool_still_runs_the_initializer_of_its_caller() -> None:
    with parent_bound_pool(2, initializer=partial(_remember, 7)) as pool:
        assert list(pool.map(_remembered, range(4))) == ["7"] * 4
