from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import psutil

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

__all__ = ["open_elsewhere", "wait_for_exit"]


def wait_for_exit(pids: Iterable[int], seconds: float) -> None:
    processes: list[psutil.Process] = []
    for pid in pids:
        try:
            processes.append(psutil.Process(pid))
        except psutil.NoSuchProcess:
            continue
    psutil.wait_procs(processes, timeout=seconds)


def open_elsewhere(path: Path) -> Iterator[tuple[int, Path]]:
    wanted = path.stat()
    for pid in psutil.pids():
        folder = Path("/proc") / str(pid) / "fd"
        if pid == os.getpid():
            continue
        try:
            descriptors = list(folder.iterdir())
        except OSError:
            continue
        for descriptor in descriptors:
            try:
                found = descriptor.stat()
            except OSError:
                continue
            if (found.st_dev, found.st_ino) == (wanted.st_dev, wanted.st_ino):
                yield pid, descriptor
