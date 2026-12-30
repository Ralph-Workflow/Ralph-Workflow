from __future__ import annotations

import os
import threading
import time
from typing import TYPE_CHECKING

from ralph.agents.invoke.agent_temp_dir import (
    create_private_tmpdir,
    sweep_abandoned_private_tmpdirs,
)

if TYPE_CHECKING:
    from pathlib import Path

_A_DAY = 86_400.0


def _wait_for_the_sweep_that_creating_a_temp_dir_starts() -> None:
    for thread in threading.enumerate():
        if thread.name == "ralph-private-tmpdir-sweep":
            thread.join()


def _with_its_owner_stamp_caught_mid_write(root: Path) -> Path:
    created = create_private_tmpdir(root)
    _wait_for_the_sweep_that_creating_a_temp_dir_starts()
    stamp = root / f".{created.name}.ralph-owner"
    assert stamp.exists()
    stamp.write_text("", encoding="utf-8")
    return created


def test_a_fresh_temp_dir_whose_owner_stamp_is_empty_is_not_reclaimed(tmp_path: Path) -> None:
    created = _with_its_owner_stamp_caught_mid_write(tmp_path)

    reclaimed = sweep_abandoned_private_tmpdirs(tmp_path)

    assert reclaimed == 0
    assert created.is_dir()


def test_an_old_temp_dir_with_an_unreadable_owner_stamp_is_still_reclaimed(
    tmp_path: Path,
) -> None:
    created = _with_its_owner_stamp_caught_mid_write(tmp_path)
    a_day_ago = time.time() - _A_DAY
    os.utime(created, (a_day_ago, a_day_ago))

    reclaimed = sweep_abandoned_private_tmpdirs(tmp_path)

    assert reclaimed == 1
    assert not created.exists()
