from __future__ import annotations

import mmap
import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ralph.agents.registry import builtin_agents
from ralph.process import manager

if TYPE_CHECKING:
    import pytest

_REPO_DIR = Path(__file__).resolve().parents[1]
_SUPERVISOR = str(Path(manager.__file__).with_name("_supervisor.py"))
_REAL_AGENT_MARKERS = ("live_agy", "smoke")
_NOTE_BYTES = 4096


class _Starts:
    def __init__(self) -> None:
        self.note = mmap.mmap(-1, _NOTE_BYTES)
        self.programs: frozenset[str] = frozenset()
        self.folders: tuple[Path, ...] = ()
        self.test: pytest.Item | None = None


_STARTS = _Starts()


class RealAgentStartError(PermissionError):
    pass


def prepare_agent_start_guard(test_folder: Path) -> None:
    _STARTS.programs = frozenset(
        Path(agent.cmd.split()[0]).name for agent in builtin_agents().values()
    )
    _STARTS.folders = (_REPO_DIR, test_folder.absolute())


def watch_agent_starts(test: pytest.Item | None) -> None:
    _STARTS.test = test


def take_refused_agent_start() -> str:
    if _STARTS.note[0] == 0:
        return ""
    text = _STARTS.note[:].split(b"\0", 1)[0].decode("utf-8", "replace")
    _STARTS.note[0] = 0
    return text


def _words(argv: object) -> list[str]:
    if isinstance(argv, str | bytes | os.PathLike):
        return [os.fsdecode(argv)]
    if not isinstance(argv, Sequence):
        return []
    return [os.fsdecode(word) for word in argv if isinstance(word, str | bytes | os.PathLike)]


def _is_stand_in(program: str, env: object) -> bool:
    found: str | None = program
    if os.sep not in program:
        path = os.pathsep.join(os.get_exec_path(env if isinstance(env, Mapping) else None))
        found = shutil.which(program, path=path)
    return found is not None and any(
        Path(found).absolute().is_relative_to(folder)
        for folder in (*_STARTS.folders, tempfile.gettempdir())
    )


def _real_agent_program(program: str, argv: object, env: object) -> str | None:
    words = _words(argv)
    if _SUPERVISOR in words:
        words = words[words.index(_SUPERVISOR) + 1 :]
        program = words[0] if words else program
    if Path(program).name not in _STARTS.programs or _is_stand_in(program, env):
        return None
    return program


def refuse_real_agent_start(event: str, args: tuple[object, ...]) -> None:
    argv = args[1]
    words = _words(argv)
    program = words[0] if event == "os.exec" and words else os.fsdecode(str(args[0]))
    started = _real_agent_program(program, argv, args[-1])
    test = _STARTS.test
    if started is None or (
        test is not None and any(test.get_closest_marker(name) for name in _REAL_AGENT_MARKERS)
    ):
        return
    note = f"{test.nodeid if test is not None else 'the test session'} tried to start {started!r}"
    written = note.encode("utf-8", "replace")[: _NOTE_BYTES - 1]
    _STARTS.note[: len(written) + 1] = written + b"\0"
    raise RealAgentStartError(f"{note}: tests use a stand-in for an agent program")
