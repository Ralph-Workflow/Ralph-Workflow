from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND

if TYPE_CHECKING:
    from collections.abc import Sequence

_DEATH_SIGNAL_OPTION: Final = b"pdeathsig"
_RUN_IF_PARENT_ALIVE: Final = '[ "$PPID" = "$0" ] && exec "$@"'


class ParentDeathLauncher(NamedTuple):
    setpriv: str
    shell: str


def parent_death_invocation(
    launcher: ParentDeathLauncher, command: Sequence[str], *, parent_pid: int
) -> list[str]:
    return [
        launcher.setpriv,
        "--pdeathsig",
        "TERM",
        "--",
        launcher.shell,
        "-c",
        _RUN_IF_PARENT_ALIVE,
        str(parent_pid),
        *[os.fsdecode(argument) for argument in command],
    ]


def find_parent_death_launcher() -> ParentDeathLauncher | None:
    setpriv, shell = shutil.which("setpriv"), shutil.which("sh")
    if setpriv is None or shell is None:
        return None
    try:
        sets_death_signal = _DEATH_SIGNAL_OPTION in DEFAULT_FILE_BACKEND.read_bytes(Path(setpriv))
    except OSError:
        return None
    return ParentDeathLauncher(setpriv, shell) if sets_death_signal else None


PARENT_DEATH_LAUNCHER: Final = find_parent_death_launcher()
