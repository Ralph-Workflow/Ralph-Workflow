from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def let_the_file_clock_move_on(root: Path, marker: Path) -> None:
    newest = max(path.lstat().st_ctime_ns for path in root.iterdir())
    marker.touch()
    while marker.stat().st_ctime_ns <= newest:
        marker.touch()
    marker.unlink()


__all__ = ["let_the_file_clock_move_on"]
