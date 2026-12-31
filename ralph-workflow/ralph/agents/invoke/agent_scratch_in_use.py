from __future__ import annotations

import os
import re
import sys
from typing import TYPE_CHECKING, Final

import psutil

from ralph.agents.invoke.agent_scratch import SCRATCH_DIR_ENV, SCRATCH_RELPATH, scratch_dir

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

_SCRATCH_SPOKEN: Final[re.Pattern[str]] = re.compile(
    rf"\b{SCRATCH_DIR_ENV}\b|{re.escape(SCRATCH_RELPATH.as_posix())}(?![\w.-])"
)
_COMPUTED_NAME: Final[re.Pattern[str]] = re.compile(
    rf"(?:{SCRATCH_DIR_ENV}\}}?|{re.escape(SCRATCH_RELPATH.as_posix())})[\"']?/[\w.-]*[*?\[{{$`]"
)


def _reported(read: Callable[[], Iterable[str]]) -> tuple[str, ...]:
    try:
        return tuple(read())
    except (psutil.Error, OSError, SystemError, ValueError):
        return ()


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(f"{folder}{os.sep}")


def _spoken_as(name: str, start: str = r"(?<![\w.-])") -> re.Pattern[str]:
    return re.compile(rf"{start}{re.escape(name)}(?![\w.-])")


def _relative_arguments(directory: str, arguments: tuple[str, ...]) -> list[str]:
    values = {part for word in arguments for part in (word, word.partition("=")[2]) if part}
    return [os.path.normpath(f"{directory}/{value}") for value in values if value[0] not in "/-"]


class _Entry:
    def __init__(self, path: Path, workspace_root: Path) -> None:
        scratch = scratch_dir(workspace_root)
        self._workspace = str(workspace_root.resolve())
        self._scratch = frozenset((str(scratch), str(scratch.resolve())))
        self._folder = str(path.resolve())
        self._paths = [_spoken_as(spelled, start="") for spelled in {str(path), self._folder}]
        self._in_scratch = str(path.parent) in self._scratch
        self._name = path.name
        self._spoken_name = _spoken_as(path.name)

    def is_used_by(self, process: psutil.Process) -> bool:
        directory = _reported(lambda: (process.cwd(),))
        arguments = _reported(process.cmdline)
        spoken = "\n".join(arguments)
        held = [*directory, *_reported(lambda: (process.exe(),))]
        if sys.platform != "win32":
            held.extend(_reported(lambda: [opened.path for opened in process.open_files()]))
        for folder in directory:
            held.extend(_relative_arguments(folder, arguments))
        if any(_under(path, self._folder) for path in held):
            return True
        if any(path.search(spoken) for path in self._paths):
            return True
        return self._in_scratch and self._is_named(process, directory, spoken)

    def _is_named(self, process: psutil.Process, directory: tuple[str, ...], spoken: str) -> bool:
        computed = _COMPUTED_NAME.search(spoken) is not None
        if not computed and self._spoken_name.search(spoken) is None:
            return False
        if not self._belongs(process, directory, spoken):
            return False
        return (
            computed
            or f"/{self._name}" in spoken
            or _SCRATCH_SPOKEN.search(spoken) is not None
            or any(_under(folder, root) for folder in directory for root in self._scratch)
        )

    def _belongs(self, process: psutil.Process, directory: tuple[str, ...], spoken: str) -> bool:
        if not directory or _under(directory[0], self._workspace):
            return True
        given = _reported(lambda: (process.environ().get(SCRATCH_DIR_ENV, ""),))
        if given and given[0]:
            return given[0] in self._scratch
        return SCRATCH_DIR_ENV in spoken


def is_in_use(path: Path, workspace_root: Path) -> bool:
    try:
        entry = _Entry(path, workspace_root)
        return any(entry.is_used_by(process) for process in psutil.process_iter())
    except (psutil.Error, OSError, SystemError):
        return True


__all__ = ["is_in_use"]
