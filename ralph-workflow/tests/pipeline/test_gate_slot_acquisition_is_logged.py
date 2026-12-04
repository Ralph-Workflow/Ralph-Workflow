from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.pipeline.publication_gate_slots import acquire_gate_slot

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.timeout_seconds(10)


def test_a_slot_acquired_after_waiting_is_logged_with_the_wait(tmp_path: Path) -> None:
    held = acquire_gate_slot(slots=1, directory=tmp_path)
    assert held is not None
    clock = [0.0]

    def release_after_a_while(seconds: float) -> bool:
        clock[0] += seconds + 40.0
        held.close()
        return False

    logs: list[str] = []
    sink = logger.add(lambda message: logs.append(str(message)), level="INFO")
    try:
        handle = acquire_gate_slot(
            slots=1,
            directory=tmp_path,
            monotonic=lambda: clock[0],
            wait=release_after_a_while,
        )
    finally:
        logger.remove(sink)
    assert handle is not None
    handle.close()

    assert any("acquired a publication gate slot after 45s" in line for line in logs)
