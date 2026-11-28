from __future__ import annotations

import gc
import sys
import tracemalloc

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="FSEvents is macOS only")


def test_a_discarded_fsevents_event_releases_its_memory() -> None:
    native_event = pytest.importorskip("_watchdog_fsevents").NativeEvent
    tracemalloc.start()
    try:
        baseline = tracemalloc.take_snapshot()
        for event_id in range(2000):
            event = native_event("/workspace/target/debug/build.rs", 7, 0x100, event_id)
            del event
        gc.collect()
        leftover = tracemalloc.take_snapshot().compare_to(baseline, "lineno")
    finally:
        tracemalloc.stop()

    retained = sum(stat.count_diff for stat in leftover if stat.count_diff > 0)
    assert retained < 100, f"{retained} FSEvents event objects were never freed"
