from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def open_lock_file(path: Path, flags: int) -> int:
    return os.open(path, flags, 0o600)


__all__ = ["open_lock_file"]
