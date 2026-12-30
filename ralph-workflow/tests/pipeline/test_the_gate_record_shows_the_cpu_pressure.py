from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.pipeline.cpu_pressure import CpuPressure
from ralph.pipeline.publication_gate import (
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
    publication_gate_record_path,
)

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.pipeline.publication_gate import GateRunner


def _write(pressure_file: Path, waited_microseconds: int) -> None:
    pressure_file.write_text(
        f"some avg10=0.19 avg60=5.71 avg300=10.22 total={waited_microseconds}\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n",
        encoding="utf-8",
    )


def _check(root: Path, runner: GateRunner | None) -> str:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `true`\n", encoding="utf-8")
    lines: list[str] = []
    sink = logger.add(lines.append, level="INFO", format="{message}")
    try:
        check_publication_gate(root, "HEAD", runner=runner, tree_of=lambda *_: "a" * 40)
    finally:
        logger.remove(sink)
    return "".join(lines)


def test_the_pressure_is_the_share_of_time_in_which_work_waited(tmp_path: Path) -> None:
    times = iter([100.0, 110.0])
    _write(tmp_path / "cpu", 5_000_000)
    pressure = CpuPressure(tmp_path / "cpu", monotonic=lambda: next(times))
    _write(tmp_path / "cpu", 8_000_000)

    assert pressure.percent() == pytest.approx(30.0)


@pytest.mark.parametrize("content", [None, "", "some avg10=0.1 total=many\n"])
def test_a_host_without_the_file_has_no_pressure(tmp_path: Path, content: str | None) -> None:
    if content is not None:
        (tmp_path / "cpu").write_text(content, encoding="utf-8")

    assert CpuPressure(tmp_path / "cpu").percent() is None


@pytest.mark.parametrize("exit_code", [0, 1])
@pytest.mark.parametrize(("percent", "shown"), [(43.2, "43%"), (None, "unknown")])
def test_the_record_and_the_log_show_the_pressure(
    tmp_path: Path, percent: float | None, shown: str, exit_code: int
) -> None:
    run = PublicationGateRun(
        exit_code, "done\n", elapsed_seconds=119.0, cpu_pressure_percent=percent
    )

    log = _check(tmp_path, lambda *_: run)

    assert f"ended with exit {exit_code} after 119s at {shown} CPU pressure" in log
    record = json.loads(publication_gate_record_path(tmp_path).read_text(encoding="utf-8"))
    assert record["cpu_pressure_percent"] == percent
    result = last_publication_gate_result(tmp_path)
    assert result is not None
    assert result.cpu_pressure_percent == percent


def test_a_real_run_is_measured_where_the_host_can(tmp_path: Path) -> None:
    known = CpuPressure().percent() is not None

    _check(tmp_path, None)

    result = last_publication_gate_result(tmp_path)
    assert result is not None
    assert (result.cpu_pressure_percent is not None) == known
