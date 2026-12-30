from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

import psutil
import pytest

from ralph.executor.process import ProcessResult
from ralph.process.session_orphan_reaper import reap_marked_processes
from ralph.verify import run_verify

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

_SLEEP = "[sys.executable, '-c', 'import time; time.sleep(120)']"

_SHARD = f"""
import os, pathlib, subprocess, sys, time
pids = pathlib.Path(sys.argv[1])
def start(**options):
    return subprocess.Popen({_SLEEP}, stdout=subprocess.DEVNULL, **options).pid
found = {{
    "shard": os.getpid(),
    "same_group": start(),
    "own_session": start(start_new_session=True),
    "own_session_without_environment": start(start_new_session=True, env={{}}),
}}
grandchild = (
    "import subprocess, sys;"
    "print(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],"
    "start_new_session=True, stdout=subprocess.DEVNULL).pid)"
)
found["detached_grandchild"] = int(subprocess.check_output([sys.executable, "-c", grandchild]))
partial = pids.with_suffix(".partial")
partial.write_text("\\n".join(f"{{name}} {{pid}}" for name, pid in found.items()))
partial.rename(pids)
time.sleep(120)
"""

_FAILING_SHARD = """
import pathlib, sys, time
while not pathlib.Path(sys.argv[1]).exists():
    time.sleep(0.02)
while not pathlib.Path(sys.argv[2]).exists():
    time.sleep(0.02)
sys.exit(1)
"""

_RUN = """
import pathlib, sys, time
from ralph import test_suites
root = pathlib.Path(sys.argv[1])
scripts = [root / name for name in sys.argv[3:]]
files = tuple(f"tests/test_{index}.py" for index in range(len(scripts)))
test_suites._pytest_workers = lambda: str(len(scripts))
def spawn(command, *, cwd, env):
    return test_suites._default_spawner(
        (sys.executable, str(scripts.pop(0)), str(root / "pids"), str(root / "go")),
        cwd=cwd,
        env=env,
    )
def clock():
    expired = sys.argv[2] == "expires" and (root / "go").exists()
    return time.monotonic() + (1000.0 if expired else 0.0)
test_suites.REQUIRED_AUTO_INTEGRATE_E2E_FILES = ()
sys.exit(
    test_suites.run_test_suites(
        cwd=root,
        suite_timeout_seconds=60.0,
        monotonic=clock,
        spawner=spawn,
        file_discoverer=lambda _cwd: files,
        file_weigher=lambda _cwd, _path: 1,
    )
)
"""


def _is_running(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _wait_until(condition: threading.Event, path: Path) -> None:
    deadline = time.monotonic() + 15.0
    while not path.exists():
        assert time.monotonic() < deadline, f"{path} was never written"
        condition.wait(0.02)


class _Run:
    def __init__(self, root: Path, *, limit: str, scripts: Sequence[str]) -> None:
        (root / "endless").write_text(textwrap.dedent(_SHARD), encoding="utf-8")
        (root / "failing").write_text(textwrap.dedent(_FAILING_SHARD), encoding="utf-8")
        self._root = root
        temporary = root / "tmp"
        temporary.mkdir()
        self.process = subprocess.Popen(
            [sys.executable, "-c", _RUN, str(root), limit, *scripts],
            env={**os.environ, "TMPDIR": str(temporary), "RALPH_MCP_OWNER_PID": "1"},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.pids: dict[str, int] = {}

    def wait_for_shard(self) -> None:
        _wait_until(threading.Event(), self._root / "pids")
        for line in (self._root / "pids").read_text(encoding="utf-8").splitlines():
            name, _, pid = line.partition(" ")
            self.pids[name] = int(pid)
        assert all(_is_running(pid) for pid in self.pids.values())

    def survivors(self) -> list[str]:
        return [name for name, pid in self.pids.items() if _is_running(pid)]

    def clean_up(self) -> None:
        for name in self.survivors():
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.pids[name], signal.SIGKILL)
        with contextlib.suppress(psutil.NoSuchProcess):
            for child in psutil.Process(self.process.pid).children(recursive=True):
                with contextlib.suppress(psutil.NoSuchProcess):
                    child.kill()
        self.process.kill()
        self.process.wait(timeout=10)


@contextlib.contextmanager
def _run(root: Path, *scripts: str, limit: str = "never") -> Iterator[_Run]:
    run = _Run(root, limit=limit, scripts=scripts)
    try:
        run.wait_for_shard()
        yield run
    finally:
        run.clean_up()


def _sleeper(root: Path, **environment: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        cwd=root,
        env={**os.environ, **environment},
        start_new_session=True,
    )


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(40)
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupted_run_ends_everything_its_tests_started(tmp_path: Path, signum: int) -> None:
    with _run(tmp_path, "endless") as run:
        run.process.send_signal(signum)

        assert run.process.wait(timeout=20) != 0
        assert run.survivors() == []


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(40)
def test_a_run_past_its_time_limit_ends_everything_its_tests_started(tmp_path: Path) -> None:
    with _run(tmp_path, "endless", limit="expires") as run:
        (tmp_path / "go").touch()

        assert run.process.wait(timeout=20) == 124
        assert run.survivors() == []


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(40)
def test_the_early_stop_ends_everything_the_other_shards_started(tmp_path: Path) -> None:
    with _run(tmp_path, "endless", "failing") as run:
        (tmp_path / "go").touch()

        assert run.process.wait(timeout=20) == 1
        assert run.survivors() == []


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(40)
def test_cleaning_up_an_unfinished_run_leaves_no_shard_behind(tmp_path: Path) -> None:
    with _run(tmp_path, "endless", "failing") as run:
        shards = psutil.Process(run.process.pid).children()

    left = [shard for shard in shards if _is_running(shard.pid)]
    for shard in left:
        shard.kill()
    assert len(shards) == 2
    assert left == []


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(40)
def test_processes_of_someone_else_survive_the_end_of_a_run(tmp_path: Path) -> None:
    with _run(tmp_path, "endless") as run:
        others = [
            _sleeper(tmp_path),
            _sleeper(tmp_path, RALPH_TEST_RUN_someone_else="1"),
            _sleeper(tmp_path, RALPH_PROCESS_SCOPE="agent-someone-else"),
        ]
        try:
            run.process.send_signal(signal.SIGINT)
            run.process.wait(timeout=20)

            assert run.survivors() == []
            assert [other.poll() for other in others] == [None, None, None]
        finally:
            for other in others:
                other.kill()
                other.wait(timeout=10)


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(40)
def test_an_interrupted_verify_ends_what_its_killed_test_step_left(tmp_path: Path) -> None:
    left: list[subprocess.Popen[bytes]] = []

    def runner(
        command: str, args: Sequence[str] = (), *, env: dict[str, str] | None = None, **_: object
    ) -> ProcessResult:
        if (command, tuple(args)) == ("make", ("test",)):
            left.append(_sleeper(tmp_path, **(env or {})))
            raise KeyboardInterrupt
        return ProcessResult(command=(command, *args), returncode=0, stdout="", stderr="")

    try:
        with pytest.raises(KeyboardInterrupt):
            run_verify(cwd=tmp_path, runner=runner)

        assert [process.wait(timeout=1) for process in left] == [-signal.SIGTERM]
    finally:
        for process in left:
            process.kill()
            process.wait(timeout=10)


def _fake_process(
    root: Path, pid: int, parent: int, started: int, environment: Mapping[str, str]
) -> None:
    directory = root / str(pid)
    directory.mkdir()
    padding = " ".join("0" for _ in range(17))
    (directory / "stat").write_text(
        f"{pid} (x) S {parent} {padding} {started} 0\n", encoding="utf-8"
    )
    (directory / "environ").write_bytes(
        b"\0".join(f"{name}={value}".encode() for name, value in environment.items())
    )


def test_only_marked_processes_and_their_descendants_are_selected(tmp_path: Path) -> None:
    mark = {"RALPH_TEST_RUN_mine": "1"}
    _fake_process(tmp_path, 100, 1, 900, {**mark, "RALPH_MCP_OWNER_PID": "9999"})
    _fake_process(tmp_path, 101, 100, 900, {})
    _fake_process(tmp_path, 200, 1, 900, {"RALPH_TEST_RUN_other": "1"})
    _fake_process(tmp_path, 201, 1, 900, {"RALPH_TEST_RUN_mine": "10"})
    _fake_process(tmp_path, 202, 1, 900, {"NOTE": "RALPH_TEST_RUN_mine=1"})
    _fake_process(tmp_path, 203, 1, 100, mark)
    _fake_process(tmp_path, os.getpid(), 1, 900, mark)
    ended: list[int] = []

    reap_marked_processes(
        "RALPH_TEST_RUN_mine",
        started_after_ticks=500,
        proc_root=tmp_path,
        signal_fn=lambda pid, _signum: ended.append(pid),
        alive_fn=lambda _pid: False,
    )

    assert ended == [100, 101]
