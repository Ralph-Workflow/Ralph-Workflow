from __future__ import annotations

import os
import signal
from typing import TYPE_CHECKING

from ralph.diagnostics.heap_census import census_path, install_heap_census, write_heap_census

if TYPE_CHECKING:
    from pathlib import Path


class _LeakedRecord:
    pass


def test_the_census_counts_live_objects_by_type(tmp_path: Path) -> None:
    kept = [_LeakedRecord() for _ in range(5000)]

    written = write_heap_census(tmp_path)

    lines = written.read_text(encoding="utf-8").splitlines()
    assert written == census_path(tmp_path, os.getpid())
    assert lines[0].startswith("pid ")
    assert any(
        line.split()[-1].endswith("_LeakedRecord") and int(line.split()[0]) >= 5000
        for line in lines[1:]
    )
    assert kept


def test_sigusr2_writes_a_census_without_stopping_the_process(tmp_path: Path) -> None:
    previous = install_heap_census(tmp_path)
    assert previous is not None
    try:
        os.kill(os.getpid(), signal.SIGUSR2)
        assert census_path(tmp_path, os.getpid()).read_text(encoding="utf-8").startswith("pid ")
    finally:
        signal.signal(signal.SIGUSR2, previous)
