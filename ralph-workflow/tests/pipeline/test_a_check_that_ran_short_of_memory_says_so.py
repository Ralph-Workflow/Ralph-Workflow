from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.executor.process import ProcessRunOptions, run_process
from ralph.pipeline.memory_stall import MemoryStall, memory_watch_command, start_memory_meter
from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
    red_gate_planning_notice,
)

if TYPE_CHECKING:
    from collections.abc import Callable

_ROOT = Path("/sys/fs/cgroup")
_SLICE = _ROOT / "user.slice"
_OWN = _SLICE / "run@1.scope"
_GIBIBYTE = 1024**3
_HIGH = str(_OWN / "memory.high")
_TOO_SLOW = "Tests exceeded its 60 second timeout\n❌ Tests failed in 60.2s\n"


class _Groups:
    def __init__(self) -> None:
        self.files: dict[Path, str] = {Path("/proc/self/cgroup"): "0::/user.slice/run@1.scope\n"}
        self.group(_OWN, high=15 * _GIBIBYTE)
        self.group(_SLICE, high=56 * _GIBIBYTE)
        self.stall(5.0)

    def group(
        self, folder: Path, *, high: int | str = "max", reached: int = 7, most: int | str = "max"
    ) -> None:
        self.files[folder / "memory.high"] = f"{high}\n"
        self.files[folder / "memory.max"] = f"{most}\n"
        self.files[folder / "memory.events.local"] = f"low 0\nhigh {reached}\nmax 0\noom 0\n"

    def stall(self, seconds: float) -> None:
        self.files[_OWN / "memory.pressure"] = (
            "some avg10=0.00 avg60=0.00 avg300=0.00 total=99000000\n"
            f"full avg10=0.00 avg60=0.00 avg300=0.00 total={int(seconds * 1_000_000)}\n"
        )

    def read(self, path: Path) -> str:
        try:
            return self.files[path]
        except KeyError:
            raise FileNotFoundError(path) from None


def _measure(change: Callable[[_Groups], None]) -> MemoryStall | None:
    groups = _Groups()
    stop = start_memory_meter(groups.read)
    groups.stall(89.0)
    groups.group(_OWN, high=15 * _GIBIBYTE, reached=900)
    change(groups)
    return stop()


def test_the_stall_is_measured_over_the_run_and_names_the_limit_that_was_reached() -> None:
    assert _measure(lambda _groups: None) == MemoryStall(84.0, 15 * _GIBIBYTE, _HIGH)


def test_a_limit_further_up_is_named_when_only_that_one_was_reached() -> None:
    def reach_the_slice(groups: _Groups) -> None:
        groups.group(_OWN, high=15 * _GIBIBYTE)
        groups.group(_SLICE, high=56 * _GIBIBYTE, reached=8)

    assert _measure(reach_the_slice) == MemoryStall(
        84.0, 56 * _GIBIBYTE, str(_SLICE / "memory.high")
    )


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda g: g.group(_OWN, high=15 * _GIBIBYTE), id="no-limit-reached"),
        pytest.param(lambda g: g.stall(5.0), id="no-stall"),
        pytest.param(lambda g: g.stall(1.0), id="the-stall-restarted"),
        pytest.param(
            lambda g: g.group(_SLICE, high=56 * _GIBIBYTE, reached=0), id="a-counter-restarted"
        ),
        pytest.param(lambda g: g.group(_OWN, high=20 * _GIBIBYTE, reached=900), id="another-limit"),
        pytest.param(lambda g: g.group(_OWN, reached=900), id="the-limit-was-lifted"),
        pytest.param(
            lambda g: g.files.update({Path("/proc/self/cgroup"): "0::/user.slice\n"}),
            id="ralph-was-moved",
        ),
        pytest.param(lambda g: g.files.pop(_OWN / "memory.pressure"), id="the-file-vanished"),
        pytest.param(
            lambda g: g.files.update({_OWN / "memory.pressure": "full total=many\n"}),
            id="an-unknown-form",
        ),
    ],
)
def test_a_run_that_cannot_be_measured_soundly_has_no_stall(
    change: Callable[[_Groups], None],
) -> None:
    assert _measure(change) is None


def test_a_move_to_a_group_with_the_same_limits_above_it_has_no_stall() -> None:
    groups = _Groups()
    groups.group(_OWN)
    stop = start_memory_meter(groups.read)
    groups.files[Path("/proc/self/cgroup")] = "0::/user.slice/other.scope\n"
    groups.files[_SLICE / "other.scope" / "memory.pressure"] = "full avg10=0.00 total=99000000\n"
    groups.group(_SLICE, high=56 * _GIBIBYTE, reached=900)

    assert stop() is None


@pytest.mark.parametrize(
    "own_group",
    [None, "", "4:memory:/user.slice\n", "0::/../elsewhere\n", "0::/no/such/group\n"],
)
def test_a_machine_without_these_files_says_nothing(own_group: str | None) -> None:
    groups = _Groups()
    groups.files.pop(Path("/proc/self/cgroup"))
    if own_group is not None:
        groups.files[Path("/proc/self/cgroup")] = own_group

    assert start_memory_meter(groups.read)() is None
    assert memory_watch_command(groups.read) == ""


def test_without_a_limit_there_is_no_command() -> None:
    groups = _Groups()
    groups.group(_OWN)
    groups.group(_SLICE)

    assert memory_watch_command(groups.read) == ""


def test_the_command_shows_the_stall_and_the_tightest_limit(tmp_path: Path) -> None:
    groups = _Groups()
    command = memory_watch_command(groups.read)
    assert str(_SLICE / "memory.high") not in command

    folder = tmp_path / "a group"
    folder.mkdir()
    (folder / "memory.pressure").write_text("some total=3\nfull avg60=44.00 avg300=9.00 total=2\n")
    (folder / "memory.current").write_text(f"{14 * _GIBIBYTE}\n")
    (folder / "memory.high").write_text(f"{15 * _GIBIBYTE}\n")
    shown = run_process(
        "sh",
        ("-c", command.replace(str(_OWN), f"'{folder}'")),
        options=ProcessRunOptions(cwd=tmp_path, timeout=5.0),
    )

    assert shown.stdout == (
        "full avg60=44.00 avg300=9.00 total=2\n14336 MiB used, limit 15360 MiB\n"
    )


def test_the_command_says_so_when_the_limit_was_lifted(tmp_path: Path) -> None:
    command = memory_watch_command(_Groups().read)
    (tmp_path / "memory.pressure").write_text("full avg60=0.00 total=2\n")
    (tmp_path / "memory.current").write_text(f"{14 * _GIBIBYTE}\n")
    (tmp_path / "memory.high").write_text("max\n")

    shown = run_process(
        "sh",
        ("-c", command.replace(str(_OWN), str(tmp_path))),
        options=ProcessRunOptions(cwd=tmp_path, timeout=5.0),
    )

    assert shown.stdout == "full avg60=0.00 total=2\n14336 MiB used, limit none\n"


_STALL = MemoryStall(84.4, 15 * _GIBIBYTE, _HIGH)
_RUN = PublicationGateRun(1, _TOO_SLOW, elapsed_seconds=108.0, memory_stall=_STALL)


def _check(root: Path, run: PublicationGateRun) -> tuple[PublicationGateResult, str]:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `check`\n", encoding="utf-8")
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", format="{message}")
    try:
        check_publication_gate(
            root, "HEAD", runner=lambda *_: run, tree_of=lambda *_: f"{run.exit_code}" * 40
        )
    finally:
        logger.remove(sink)
    result = last_publication_gate_result(root)
    assert result is not None
    return result, "".join(lines)


def test_the_record_and_every_notice_name_the_seconds_and_the_limit(tmp_path: Path) -> None:
    result, log = _check(tmp_path, _RUN)

    assert result.memory_stall == _STALL
    notice = result.planning_notice()
    planner = red_gate_planning_notice(tmp_path, tree_of=lambda *_: "1" * 40)
    for told in (result.feedback(), planner, notice.for_reviewer, log):
        assert "Short of memory: for 84 of 108 s" in told
        assert f"A memory limit of 15 GiB was reached in that run (`{_HIGH}`)" in told
        assert "may have been cut off because of it" in told
        assert "fewer heavy steps at once, or a higher limit" in told


@pytest.mark.parametrize(
    ("stalled", "elapsed", "says"),
    [
        (22.0, 94.0, True),
        (10.7, 108.0, False),
        (10.9, 108.0, True),
        (29.0, 1200.0, False),
        (30.0, 1200.0, True),
        (108.5, 108.0, True),
        (200.0, 108.0, False),
    ],
)
def test_only_a_relevant_and_possible_stall_is_named(
    tmp_path: Path, stalled: float, elapsed: float, says: bool
) -> None:
    stall = replace(_STALL, seconds=stalled)

    result, log = _check(tmp_path, replace(_RUN, elapsed_seconds=elapsed, memory_stall=stall))

    assert ("Short of memory" in result.feedback()) is says
    assert ("Short of memory" in log) is says


def test_a_passed_check_says_nothing(tmp_path: Path) -> None:
    result, log = _check(tmp_path, replace(_RUN, exit_code=0, output="ok\n"))

    assert "memory" not in log
    assert "Short of memory" not in result.feedback()


@pytest.mark.parametrize("output", [_TOO_SLOW, f"{_TOO_SLOW}1 failed, 3 passed\n", "x\n"])
def test_a_stall_changes_no_verdict_and_no_count(tmp_path: Path, output: str) -> None:
    with_stall, _log = _check(tmp_path / "a", replace(_RUN, output=output))
    without, _log = _check(tmp_path / "b", replace(_RUN, output=output, memory_stall=None))

    assert replace(with_stall, memory_stall=None, output_file="") == replace(
        without, output_file=""
    )
    assert with_stall.routes_back_to_development == without.routes_back_to_development
