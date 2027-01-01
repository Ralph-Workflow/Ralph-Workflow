from __future__ import annotations

import re
import sys
from pathlib import Path

import psutil
import pytest

from ralph.executor.process import ProcessResult, ProcessRunOptions, run_process
from ralph.pipeline.gate_time_limit import failed_on_time_only
from ralph.runtime import SUITE_TIMEOUT_ENV, TEST_TIMEOUT_ENV

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]

_REPO_ROOT = Path(__file__).resolve().parents[1]
_EXIT_CODE = 124
_LIMIT_SECONDS = 2.0
_SLEEPS = "import time\n\n\ndef test_quick():\n    pass\n\n\ndef test_slow({fixture}):\n    time.sleep(60)\n"
_FULL_STDERR = """
import os, sys
import pytest

reader, writer = os.pipe()
os.set_blocking(writer, False)
try:
    while True:
        os.write(writer, b"x" * 4096)
except BlockingIOError:
    os.set_blocking(writer, True)
os.dup2(writer, 2)
sys.exit(pytest.main(sys.argv[1:]))
"""
_NO_THREAD_FOR_THE_MESSAGE = """
import sys, threading
import pytest

start = threading.Thread.start

def limited(thread):
    if "message" in thread.name:
        raise RuntimeError("can't start new thread")
    start(thread)

threading.Thread.start = limited
sys.exit(pytest.main(sys.argv[1:]))
"""
_STARTS_A_CHILD = """
import pathlib, subprocess, sys, time


def test_slow():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    pathlib.Path("child").write_text(str(child.pid))
    time.sleep(60)
"""
_A_WORKER_CRASHED = """
import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    if item.name != "test_slow":
        return
    place = ("test_sample.py", None, "test_gone")
    hook = item.config.hook
    hook.pytest_runtest_logstart(nodeid="test_sample.py::test_gone", location=place)
    hook.pytest_runtest_logreport(
        report=pytest.TestReport(
            nodeid="test_sample.py::test_gone",
            location=place,
            keywords={},
            outcome="failed",
            longrepr="worker 'gw0' crashed",
            when="???",
        )
    )
"""


def _run(
    folder: Path, source: str, *options: str, launcher: tuple[str, ...] = ("-m", "pytest")
) -> ProcessResult:
    (folder / "test_sample.py").write_text(source, encoding="utf-8")
    return run_process(
        sys.executable,
        [
            *launcher,
            "-p",
            "ralph.testing.pytest_timeout_plugin",
            "-c",
            str(_REPO_ROOT / "pytest.ini"),
            "--rootdir",
            str(folder),
            *options,
            "test_sample.py",
        ],
        options=ProcessRunOptions(
            cwd=folder,
            env={
                SUITE_TIMEOUT_ENV: str(_LIMIT_SECONDS),
                TEST_TIMEOUT_ENV: "60",
                "PYTHONPATH": str(_REPO_ROOT),
            },
            env_remove=frozenset({"PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTEST_ADDOPTS"}),
            timeout=15.0,
        ),
    )


@pytest.mark.parametrize(
    ("fixture", "options"),
    [("", ()), ("", ("-s",)), ("capfd", ())],
    ids=["default capture", "no capture", "capfd"],
)
def test_the_running_test_the_time_and_the_limit_are_named(
    tmp_path: Path, fixture: str, options: tuple[str, ...]
) -> None:
    result = _run(tmp_path, _SLEEPS.format(fixture=fixture), *options)

    assert result.returncode == _EXIT_CODE
    assert "Test suite exceeded the 2.0s wall-clock limit" in result.stderr
    ending = result.stderr.rstrip().splitlines()[-2:]
    stopped = re.match(r"pytest was stopped after ([\d.]+) s by the suite limit of 2 s", ending[0])
    assert stopped is not None
    assert float(stopped[1]) >= _LIMIT_SECONDS
    assert "Tests finished before: 1." in ending[0]
    assert ending[1].startswith("Running at the time, for ")
    assert ending[1].endswith("test_sample.py::test_slow")


def test_a_limit_reached_during_collection_names_no_test(tmp_path: Path) -> None:
    result = _run(tmp_path, "import time\n\ntime.sleep(60)\n")

    assert result.returncode == _EXIT_CODE
    assert "Tests finished before: 0." in result.stderr
    assert result.stderr.rstrip().endswith("No test was running at the time.")


@pytest.mark.parametrize(
    "launcher", [_FULL_STDERR, _NO_THREAD_FOR_THE_MESSAGE], ids=["unread output", "no thread"]
)
def test_a_message_that_cannot_be_written_does_not_keep_pytest_alive(
    tmp_path: Path, launcher: str
) -> None:
    result = _run(tmp_path, _SLEEPS.format(fixture=""), launcher=("-c", launcher))

    assert result.returncode == _EXIT_CODE


def test_no_child_is_left_behind_when_the_message_cannot_be_written(tmp_path: Path) -> None:
    result = _run(tmp_path, _STARTS_A_CHILD, launcher=("-c", _NO_THREAD_FOR_THE_MESSAGE))

    assert result.returncode == _EXIT_CODE
    assert not psutil.pid_exists(int((tmp_path / "child").read_text(encoding="utf-8")))


def test_the_message_is_no_failed_check_for_the_gate(tmp_path: Path) -> None:
    stopped = _run(tmp_path, _SLEEPS.format(fixture="")).stderr.splitlines()
    assert any("suite limit" in line for line in stopped)

    for ending in (
        ["make: *** [Makefile:3: verify] Error 124"],
        ["unit tests exceeded its 230 second timeout", "unit tests failed in 226.0s"],
    ):
        assert failed_on_time_only(
            [*stopped, *ending], stopped_by_limit=False, command="make verify"
        )


def test_a_test_whose_worker_crashed_is_finished(tmp_path: Path) -> None:
    (tmp_path / "conftest.py").write_text(_A_WORKER_CRASHED, encoding="utf-8")

    stopped = _run(tmp_path, _SLEEPS.format(fixture="")).stderr

    assert "Tests finished before: 2." in stopped
    assert "Running at the time" in stopped
    assert "test_gone" not in stopped.partition("pytest was stopped")[2]


def test_a_run_within_the_limit_says_nothing_about_it(tmp_path: Path) -> None:
    result = _run(tmp_path, "def test_quick():\n    pass\n")

    assert result.returncode == 0
    assert "suite limit" not in result.stdout + result.stderr
