from __future__ import annotations

import time
from pathlib import Path

from loguru import logger

from ralph.git._lock_recovery import (
    _STALE_GIT_LOCK_AGE_SECONDS as _STALE_AGE,
)
from ralph.git._lock_recovery import check_lock_holder


def _lock_holder_is_dead(
    lock_path: Path | str,
    gitdir: Path | str | None = None,
    gitdir_common: Path | str | None = None,
) -> bool:
    path = Path(lock_path)
    if not path.exists():
        return True
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    if age < _STALE_AGE:
        logger.warning(
            "recovery: leaving {} for the next try: it is only {:.0f}s old", path, max(age, 0.0)
        )
        return False
    resolved_gitdir = path.parent if gitdir is None else Path(gitdir)
    common_gitdir = Path(gitdir_common) if gitdir_common is not None else None
    check = check_lock_holder(path, resolved_gitdir, common_gitdir)
    if check.verdict != "dead":
        logger.warning("recovery: leaving {} for the next try: {}", path, check.describe())
    return check.verdict == "dead"
