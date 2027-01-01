from __future__ import annotations

import os
import sys
import threading
from typing import TYPE_CHECKING

import pytest

from ralph.agents import watch_capacity
from ralph.agents.watch_refusal import COUNT_TOOK_TOO_LONG

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_walk_that_outlives_its_budget_stops_instead_of_finishing": (
        "the call was renamed because it now returns why a project is not watched instead of "
        "True, and None instead of False; what is refused and what is watched stays the same. This test "
        "now also requires the cause: the count took too long"
    ),
}


def _tree(root: Path, count: int) -> None:
    for i in range(count):
        (root / f"d{i}").mkdir()


@pytest.mark.skipif(sys.platform != "linux", reason="inotify is Linux-only")
def test_the_prediction_is_reused_instead_of_rewalking_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tree(tmp_path, 5)
    walks: list[str] = []
    real_walk = os.walk

    def counting_walk(top: str) -> Iterator[tuple[str, list[str], list[str]]]:
        walks.append(str(top))
        return real_walk(top)

    monkeypatch.setattr(os, "walk", counting_walk)
    first = watch_capacity.refusal_to_watch(tmp_path, None, None, None)
    second = watch_capacity.refusal_to_watch(tmp_path, None, None, None)

    assert first == second
    assert len(walks) == 1


def test_a_walk_that_outlives_its_budget_stops_instead_of_finishing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped = threading.Event()

    def endless_walk(top: str) -> Iterator[tuple[str, list[str], list[str]]]:
        try:
            while True:
                yield top, ["d"], []
        finally:
            stopped.set()

    monkeypatch.setattr(os, "walk", endless_walk)

    refusal = watch_capacity.refusal_to_watch(tmp_path, 10**9, None, 0, budget_seconds=0.05)

    assert refusal is not None
    assert refusal.cause == COUNT_TOOK_TOO_LONG
    assert stopped.wait(timeout=5.0)
