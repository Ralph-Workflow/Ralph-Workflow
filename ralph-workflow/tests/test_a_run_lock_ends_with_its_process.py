from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from ralph.pipeline.one_run_per_folder import only_run_in

pytestmark = pytest.mark.subprocess_e2e

_RUN_WITH_SURVIVING_CHILDREN = """
import os, subprocess, sys, time
from pathlib import Path
from ralph.pipeline.one_run_per_folder import only_run_in

with only_run_in(Path(sys.argv[1]), print) as free:
    assert free
    started = subprocess.Popen(["sleep", "60"], close_fds=False, start_new_session=True)
    forked = os.fork()
    if forked == 0:
        os.setsid()
        time.sleep(60)
        os._exit(0)
    print(started.pid, forked, flush=True)
    time.sleep(60)
"""


def test_children_that_outlive_a_killed_run_do_not_keep_the_folder(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    run = subprocess.Popen(
        [sys.executable, "-c", _RUN_WITH_SURVIVING_CHILDREN, str(tmp_path)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert run.stdout is not None
    children = [int(word) for word in run.stdout.readline().split()]
    try:
        assert len(children) == 2
        run.kill()
        run.wait(20)
        for child in children:
            os.kill(child, 0)

        with only_run_in(tmp_path, pytest.fail) as free:
            assert free
    finally:
        for child in children:
            os.kill(child, signal.SIGKILL)
        run.kill()
        run.wait(20)
        run.stdout.close()


def test_a_second_worktree_of_the_same_repository_is_free(
    tmp_git_repo: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    subprocess.run(
        ["git", "worktree", "add", "-q", str(other)],
        cwd=tmp_git_repo,
        check=True,
        capture_output=True,
    )

    with only_run_in(tmp_git_repo, pytest.fail), only_run_in(other, pytest.fail) as free:
        assert free
