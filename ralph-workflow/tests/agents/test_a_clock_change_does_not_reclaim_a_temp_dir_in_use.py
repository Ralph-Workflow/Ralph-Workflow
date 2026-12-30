from __future__ import annotations

import os
from pathlib import Path

import psutil
import pytest

from ralph.agents.invoke.agent_temp_dir import (
    create_private_tmpdir,
    sweep_abandoned_private_tmpdirs,
)

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/stat").exists(), reason="process start ticks come from /proc"
)


def _stamp_of(tmpdir: Path) -> Path:
    return tmpdir.with_name(f".{tmpdir.name}.ralph-owner")


def _start_record_of(tmpdir: Path) -> Path:
    return tmpdir.with_name(f".{tmpdir.name}.ralph-owner-start")


def _step_the_wall_clock_since_the_stamp(tmpdir: Path, seconds: float) -> None:
    pid, started = _stamp_of(tmpdir).read_text(encoding="utf-8").split()
    _stamp_of(tmpdir).write_text(f"{pid} {float(started) - seconds:.3f}")


@pytest.mark.parametrize("seconds", [1.0, 3600.0, -3600.0])
def test_a_running_owner_keeps_its_temp_dir_after_the_wall_clock_stepped(
    tmp_path: Path, seconds: float
) -> None:
    live = create_private_tmpdir(tmp_path)
    _step_the_wall_clock_since_the_stamp(live, seconds)

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 0
    assert live.is_dir()


def _shift_the_recorded_start_ticks(tmpdir: Path, ticks: int) -> None:
    pid, recorded = _start_record_of(tmpdir).read_text(encoding="utf-8").split()
    _start_record_of(tmpdir).write_text(f"{pid} {int(recorded) + ticks}")


def test_a_running_owner_keeps_its_temp_dir_when_the_sweeper_sees_shifted_ticks(
    tmp_path: Path,
) -> None:
    live = create_private_tmpdir(tmp_path)
    _shift_the_recorded_start_ticks(live, 360_000)

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 0
    assert live.is_dir()


def test_a_reused_pid_does_not_keep_the_temp_dir_of_a_dead_owner(tmp_path: Path) -> None:
    abandoned = create_private_tmpdir(tmp_path)
    _shift_the_recorded_start_ticks(abandoned, -360_000)
    _step_the_wall_clock_since_the_stamp(abandoned, 3600.0)

    sweep_abandoned_private_tmpdirs(tmp_path)

    assert list(tmp_path.iterdir()) == []


def test_the_owner_stamp_keeps_the_two_fields_that_older_versions_read(tmp_path: Path) -> None:
    live = create_private_tmpdir(tmp_path)

    pid, started = _stamp_of(live).read_text(encoding="utf-8").split()

    assert int(pid) == os.getpid()
    assert abs(float(started) - psutil.Process().create_time()) < 1.0


def test_a_temp_dir_stamped_by_an_older_version_follows_its_owner(tmp_path: Path) -> None:
    live = create_private_tmpdir(tmp_path)
    _start_record_of(live).unlink()

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 0

    _step_the_wall_clock_since_the_stamp(live, 3600.0)
    sweep_abandoned_private_tmpdirs(tmp_path)

    assert not live.exists()


def test_a_start_record_whose_temp_dir_is_gone_is_swept(tmp_path: Path) -> None:
    live = create_private_tmpdir(tmp_path)
    live.rmdir()

    sweep_abandoned_private_tmpdirs(tmp_path)

    assert list(tmp_path.iterdir()) == []
