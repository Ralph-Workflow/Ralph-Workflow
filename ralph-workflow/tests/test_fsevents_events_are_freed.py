from __future__ import annotations

import gc
import sys
import tracemalloc

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="FSEvents is macOS only")

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_discarded_fsevents_event_releases_its_memory": (
        "the snapshots counted every allocation in the process, so background threads left by "
        "earlier tests in the same xdist worker were charged to FSEvents (179 objects under a full "
        "make verify, 0 alone); both snapshots now keep only allocations made from this file, "
        "where every NativeEvent is created, so a leaked event is still counted"
    ),
}

_THIS_FILE = (tracemalloc.Filter(True, __file__),)


def test_a_discarded_fsevents_event_releases_its_memory() -> None:
    native_event = pytest.importorskip("_watchdog_fsevents").NativeEvent
    tracemalloc.start()
    try:
        baseline = tracemalloc.take_snapshot().filter_traces(_THIS_FILE)
        for event_id in range(2000):
            event = native_event("/workspace/target/debug/build.rs", 7, 0x100, event_id)
            del event
        gc.collect()
        leftover = (
            tracemalloc.take_snapshot().filter_traces(_THIS_FILE).compare_to(baseline, "lineno")
        )
    finally:
        tracemalloc.stop()

    retained = sum(stat.count_diff for stat in leftover if stat.count_diff > 0)
    assert retained < 100, f"{retained} FSEvents event objects were never freed"
