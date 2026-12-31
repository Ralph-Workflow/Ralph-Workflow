from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from ralph import test_suites as test_suites_module
from ralph.test_suites import SHARD_REPORT_FINISHED, SHARD_REPORT_OPTION
from tests._test_test_suites_helpers import _FakeClock, _FakeShardProcess, _StubSpawner

if TYPE_CHECKING:
    from pathlib import Path

pytest_plugins = ("pytester",)

_EXCLUSIVE = "tests/agents/test_terminal_state_restored_on_exit.py"
_FAILED_ALPHA = "tests/test_alpha.py::test_one"
_FAILED_EXCLUSIVE = f"{_EXCLUSIVE}::test_two[sigint]"
_FINISHED = f"{SHARD_REPORT_FINISHED}\n"


@pytest.fixture(autouse=True)
def _three_shards(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    monkeypatch.setattr(
        test_suites_module,
        "discover_subprocess_e2e_files",
        lambda _cwd: ("tests/test_alpha.py", "tests/test_bravo.py", _EXCLUSIVE),
    )


def _run(root: Path, *processes: _FakeShardProcess) -> int:
    clock = _FakeClock()
    return test_suites_module.run_test_suites(
        cwd=root,
        suite_timeout_seconds=5.0,
        spawner=_StubSpawner(processes),
        file_weigher=lambda _cwd, _path: 1,
        monotonic=clock,
        wait=clock.advance,
        subprocess_e2e_only=True,
    )


def test_a_failed_e2e_shard_does_not_hide_the_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    failed = _FakeShardProcess([1], report=f"{_FAILED_ALPHA}\n{_FINISHED}")
    slow = _FakeShardProcess([None, None, 0])
    exclusive = _FakeShardProcess([1], report=f"{_FAILED_EXCLUSIVE}\n{_FINISHED}")

    assert _run(tmp_path, failed, slow, exclusive) == 1

    assert not slow.terminated
    summary = capsys.readouterr().err
    assert "3 shards: 1 passed, 2 failed, 0 without a result" in summary
    assert f"failed in shard 0: {_FAILED_ALPHA}" in summary
    assert f"failed in shard 2: {_FAILED_EXCLUSIVE}" in summary


def test_shards_stopped_by_the_time_limit_are_named_as_shards_without_a_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    passed = _FakeShardProcess([0])
    endless = _FakeShardProcess([None], report=f"{_FAILED_ALPHA}\n")

    assert _run(tmp_path, passed, endless) != 0

    summary = capsys.readouterr().err
    reason = "the suite time limit was reached"
    assert "3 shards: 1 passed, 0 failed, 2 without a result" in summary
    assert f"no result from shard 1: {reason}; files: tests/test_bravo.py" in summary
    assert f"no result from shard 2: {reason}; files: {_EXCLUSIVE}" in summary
    assert f"failed in shard 1: {_FAILED_ALPHA}" in summary


def test_a_test_that_fails_because_its_shard_is_stopped_is_not_listed_as_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stopped = _FakeShardProcess(
        [None],
        report=f"{_FAILED_ALPHA}\n",
        report_once_stopped=f"{_FAILED_ALPHA}\n{_FAILED_EXCLUSIVE}\n",
    )

    assert _run(tmp_path, _FakeShardProcess([0]), stopped) != 0

    summary = capsys.readouterr().err
    assert "no result from shard 1: the suite time limit was reached" in summary
    assert f"failed in shard 1: {_FAILED_ALPHA}" in summary
    assert _FAILED_EXCLUSIVE not in summary


def test_a_report_that_cannot_be_read_does_not_keep_a_shard_running(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    endless = _FakeShardProcess([None], report_once_stopped=f"{_FAILED_ALPHA}\n")
    still_running = endless.poll

    def poll_with_half_a_character_in_the_report() -> int | None:
        if endless.report_path is not None and not endless.terminated:
            endless.report_path.write_bytes(b"\xc3")
        return still_running()

    monkeypatch.setattr(endless, "poll", poll_with_half_a_character_in_the_report)

    assert _run(tmp_path, _FakeShardProcess([0]), endless) != 0

    assert endless.terminated
    assert f"failed in shard 1: {_FAILED_ALPHA}" in capsys.readouterr().err


def test_a_shard_that_exits_with_zero_before_pytest_finished_is_not_a_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vanished = _FakeShardProcess([0], report="")

    assert _run(tmp_path, vanished, _FakeShardProcess([0]), _FakeShardProcess([0])) != 0

    summary = capsys.readouterr().err
    assert "3 shards: 2 passed, 0 failed, 1 without a result" in summary
    assert "no result from shard 0: it exited with code 0 before pytest finished" in summary


def test_a_shard_that_crashes_without_a_failed_test_is_listed_with_its_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    crashed = _FakeShardProcess([-9], report="")

    assert _run(tmp_path, crashed, _FakeShardProcess([0]), _FakeShardProcess([0])) != 0

    assert "failed in shard 0: exit code -9, no failed test reported" in capsys.readouterr().err


def test_a_clean_e2e_lane_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path, *(_FakeShardProcess([0]) for _shard in range(3))) == 0

    assert "3 shards: 3 passed, 0 failed, 0 without a result" in capsys.readouterr().err


def test_a_real_pytest_run_reports_its_failed_tests_and_its_end(pytester: pytest.Pytester) -> None:
    pytester.makepyfile("def test_good(): pass\ndef test_bad(): assert False\n")
    report = pytester.path / "shard.report"

    pytester.runpytest_inprocess(
        "-p", "ralph.testing.pytest_shard_report_plugin", SHARD_REPORT_OPTION, str(report)
    )

    lines = report.read_text(encoding="utf-8").splitlines()
    assert lines[0].endswith("::test_bad")
    assert lines[1:] == [SHARD_REPORT_FINISHED]
