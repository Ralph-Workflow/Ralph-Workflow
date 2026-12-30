from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.executor.process import ProcessResult
from ralph.verify import run_verify

if TYPE_CHECKING:
    from collections.abc import Sequence

_RUN = """
import os, pathlib, signal, sys, tempfile
from ralph import test_suites
first, second = (int(argument) for argument in sys.argv[1:3])
removals = []
def stop_again(event, _arguments):
    if event in {"os.remove", "os.rmdir"} and not removals:
        removals.append(event)
        os.kill(os.getpid(), second)
def spawn(command, *, cwd, env):
    folder = pathlib.Path(env["TMPDIR"]).parent
    (folder / "left").write_text("x")
    print(folder, flush=True)
    if second:
        sys.addaudithook(stop_again)
    os.kill(os.getpid(), first)
    signal.pause()
test_suites._pytest_workers = lambda: "1"
test_suites.REQUIRED_AUTO_INTEGRATE_E2E_FILES = ()
test_suites.run_test_suites(
    cwd=pathlib.Path.cwd(),
    spawner=spawn,
    file_discoverer=lambda _cwd: ("tests/test_alpha.py",),
    file_weigher=lambda _cwd, _path: 1,
)
"""


def _stopped_run(temporary: Path, first: int, second: int = 0) -> Path:
    ended = subprocess.run(
        [sys.executable, "-c", _RUN, str(first), str(second)],
        env={**os.environ, "TMPDIR": str(temporary)},
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=20,
        check=False,
    )
    assert ended.returncode != 0
    folder = Path(ended.stdout.splitlines()[-1])
    assert folder.parent == temporary / "ralph-pytest-shards"
    return folder


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(30)
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_a_second_signal_does_not_interrupt_the_removal(tmp_path: Path, signum: int) -> None:
    folder = _stopped_run(tmp_path, signum, signum)

    assert list(folder.parent.iterdir()) == []


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(30)
@pytest.mark.parametrize("interrupted", [True, False])
def test_verify_removes_the_folder_of_the_test_step_it_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupted: bool
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    folders: list[Path] = []

    def runner(
        command: str, args: Sequence[str] = (), *, env: dict[str, str] | None = None, **_: object
    ) -> ProcessResult:
        killed = (command, tuple(args)) == ("make", ("test",))
        if killed:
            folders.append(_stopped_run(tmp_path, signal.SIGKILL))
            assert folders[0].exists()
            if interrupted:
                raise KeyboardInterrupt
        return ProcessResult(
            command=(command, *args), returncode=124 if killed else 0, stdout="", stderr=""
        )

    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            run_verify(cwd=tmp_path, runner=runner)
    else:
        assert run_verify(cwd=tmp_path, runner=runner) == 124

    assert list(folders[0].parent.iterdir()) == []


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(30)
def test_a_folder_that_outlived_its_owner_stays_while_a_process_works_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    folder = _stopped_run(tmp_path, signal.SIGKILL)

    def runner(command: str, args: Sequence[str] = (), **_: object) -> ProcessResult:
        return ProcessResult(command=(command, *args), returncode=124, stdout="", stderr="")

    worker = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        env={**os.environ, "TMPDIR": str(folder / "shard-0-tmp")},
    )
    try:
        run_verify(cwd=tmp_path, runner=runner)
        assert (folder / "left").exists()
    finally:
        worker.kill()
        worker.wait(timeout=10)

    run_verify(cwd=tmp_path, runner=runner)
    assert not folder.exists()
