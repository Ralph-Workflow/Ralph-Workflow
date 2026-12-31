from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from ralph.testing import shard_weights
from ralph.testing.shard_weights import (
    FileTimes,
    longest_shards,
    measured_table,
    median_times,
    rewrite_table,
    timed_command,
)

if TYPE_CHECKING:
    from pathlib import Path

_SOURCE = """BEFORE = 1
_DYNAMIC_TEST_FILE_WEIGHT_OVERRIDES: Mapping[str, int] = {
    "tests/test_old.py": 400,
}
AFTER = 2
"""


def test_each_test_is_charged_to_its_own_file(tmp_path: Path) -> None:
    now = [0.0]
    times = FileTimes(tmp_path / "shard.json", clock=lambda: now[0])
    for nodeid, seconds in (
        ("tests/a.py::one", 1.5),
        ("tests/b.py::two", 0.5),
        ("tests/a.py::three", 2.0),
    ):
        wrapper = times.pytest_runtest_protocol(SimpleNamespace(nodeid=nodeid))
        next(wrapper)
        now[0] += seconds
        with pytest.raises(StopIteration):
            wrapper.send(None)

    times.pytest_sessionfinish()

    assert json.loads((tmp_path / "shard.json").read_text(encoding="utf-8")) == {
        "tests/a.py": 3.5,
        "tests/b.py": 0.5,
    }


def test_a_measured_shard_runs_the_same_command_with_the_timer_added(tmp_path: Path) -> None:
    command = ("python", "-m", "pytest", "tests", "-q", "-m", "not smoke")

    timed = timed_command(command, tmp_path / "0.json")

    assert timed[: len(command)] == command
    assert timed[len(command) :] == (
        "-p",
        "ralph.testing.shard_weights",
        shard_weights.FILE_TIMES_OPTION,
        str(tmp_path / "0.json"),
    )


def test_several_measurements_give_the_median_of_each_file() -> None:
    assert median_times(
        [{"tests/a.py": 1.0, "tests/b.py": 4.0}, {"tests/a.py": 9.0}, {"tests/a.py": 2.0}]
    ) == {"tests/a.py": 2.0, "tests/b.py": 4.0}


def test_the_table_holds_measured_files_the_default_misjudges() -> None:
    current = {"tests/test_faster_now.py": 400, "tests/test_not_measured.py": 90}
    times = {
        "tests/test_slow.py": 10.0,
        "tests/test_as_expected.py": 0.1,
        "tests/test_faster_now.py": 0.1,
        "tests/test_many_small.py": 0.1,
    }
    defaults = {**dict.fromkeys(times, 2), "tests/test_many_small.py": 60}

    assert measured_table(current, times, defaults) == {
        "tests/test_many_small.py": 2,
        "tests/test_not_measured.py": 90,
        "tests/test_slow.py": 170,
    }


def test_only_the_table_changes_in_the_source() -> None:
    assert rewrite_table(_SOURCE, {"tests/test_b.py": 7, "tests/test_a.py": 3}) == _SOURCE.replace(
        '    "tests/test_old.py": 400,\n',
        '    "tests/test_a.py": 3,\n    "tests/test_b.py": 7,\n',
    )


def test_a_source_without_the_table_is_refused() -> None:
    with pytest.raises(ValueError, match="_DYNAMIC_TEST_FILE_WEIGHT_OVERRIDES"):
        rewrite_table("AFTER = 2\n", {})


def test_the_forecast_charges_measured_seconds_to_the_shards_the_weights_choose() -> None:
    times = {"tests/a.py": 10.0, "tests/b.py": 10.0, "tests/c.py": 1.0, "tests/d.py": 1.0}
    lanes = ((tuple(times), 2),)

    assert longest_shards(lanes, dict.fromkeys(times, 1), times) == (11.0,)
    assert longest_shards(
        lanes, {"tests/a.py": 1, "tests/b.py": 9, "tests/c.py": 9, "tests/d.py": 1}, times
    ) == (20.0,)


def test_a_red_measurement_is_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shard_weights, "run_test_suites", lambda **_kwargs: 1)

    assert shard_weights.main(("measure", str(tmp_path / "times.json"))) == 1
    assert not (tmp_path / "times.json").exists()
