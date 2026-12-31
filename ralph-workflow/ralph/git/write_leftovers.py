from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

from ralph.git.subprocess_runner import run_git
from ralph.phases._agent_internal_paths import WRITE_STAGING_GLOB

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_SURELY_ABANDONED_SECONDS: Final[float] = 3600.0


def remove_write_leftovers(root: Path, *, now: Callable[[], float] = time.time) -> int:
    listing = run_git(
        (
            "ls-files",
            "-z",
            "--others",
            "--exclude-per-directory=.gitignore",
            "--",
            f":(glob)**/{WRITE_STAGING_GLOB}",
        ),
        cwd=root,
        label="write-leftovers:list",
    )
    if listing.returncode != 0:
        return 0
    removed = 0
    for name in filter(None, listing.stdout.split("\0")):
        leftover = root / name
        try:
            if leftover.lstat().st_mtime > now() - _SURELY_ABANDONED_SECONDS:
                continue
            leftover.unlink()
        except OSError:
            continue
        removed += 1
    return removed


__all__ = ["remove_write_leftovers"]
