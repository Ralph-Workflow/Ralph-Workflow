from __future__ import annotations

import sys
from pathlib import Path
from typing import Final

STABLE_PROGRAM_NAME: Final = "ralph"
DEV_PROGRAM_NAME: Final = "rdev"


def started_program_name() -> str:
    started_as = Path(sys.argv[0]).name if sys.argv else ""
    return DEV_PROGRAM_NAME if started_as == DEV_PROGRAM_NAME else STABLE_PROGRAM_NAME


__all__ = ["DEV_PROGRAM_NAME", "STABLE_PROGRAM_NAME", "started_program_name"]
