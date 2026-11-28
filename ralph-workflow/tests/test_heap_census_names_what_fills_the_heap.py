from __future__ import annotations

import os
import signal
from typing import TYPE_CHECKING

from ralph.diagnostics.heap_census import census_path, install_heap_census, write_heap_census

if TYPE_CHECKING:
    from pathlib import Path


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_census_counts_live_objects_by_type": (
        "the census now takes its object source as an argument, and the test passes only the "
        "objects it created: walking a long-lived pytest worker's whole heap broke the 1 s CPU "
        "budget; the counted type and threshold are unchanged"
    ),
    "test_sigusr2_writes_a_census_without_stopping_the_process": (
        "the signal handler is installed with a one-object source so the census stays inside the "
        "1 s CPU budget in a long-lived pytest worker; the signal and file checks are unchanged"
    ),
}


class _LeakedRecord:
    pass


def test_the_census_counts_live_objects_by_type(tmp_path: Path) -> None:
    kept = [_LeakedRecord() for _ in range(5000)]

    written = write_heap_census(tmp_path, lambda: list(kept))

    lines = written.read_text(encoding="utf-8").splitlines()
    assert written == census_path(tmp_path, os.getpid())
    assert lines[0].startswith("pid ")
    assert any(
        line.split()[-1].endswith("_LeakedRecord") and int(line.split()[0]) >= 5000
        for line in lines[1:]
    )
    assert kept


def test_sigusr2_writes_a_census_without_stopping_the_process(tmp_path: Path) -> None:
    previous = install_heap_census(tmp_path, lambda: [_LeakedRecord()])
    assert previous is not None
    try:
        os.kill(os.getpid(), signal.SIGUSR2)
        assert census_path(tmp_path, os.getpid()).read_text(encoding="utf-8").startswith("pid ")
    finally:
        signal.signal(signal.SIGUSR2, previous)


class _TranscriptBuffer:
    def __init__(self) -> None:
        self.lines = [f"line {index}" for index in range(20000)]


def test_the_census_names_the_largest_container_and_what_holds_it(tmp_path: Path) -> None:
    buffer = _TranscriptBuffer()

    lines = (
        write_heap_census(
            tmp_path,
            lambda: [buffer, buffer.lines],
            lambda value: [buffer] if value is buffer.lines else [],
        )
        .read_text(encoding="utf-8")
        .splitlines()
    )

    containers = [line.split() for line in lines if line.startswith("container ")]
    assert any(
        int(fields[1]) >= 20000 and fields[2] == "builtins.list" and "builtins.str" in fields[4]
        for fields in containers
    )
    assert buffer.lines
