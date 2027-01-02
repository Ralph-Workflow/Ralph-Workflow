from __future__ import annotations

import contextlib
import json
import os
import signal
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

import psutil
from loguru import logger

from ralph.checked_accessors import as_object_dict, as_str, loads_json
from ralph.git._held_back_state import worktree_git_dir
from ralph.git._worktree_lease import take_lease_flock
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import (
    atomic_write_text_if_changed,
    write_text_if_changed,
)
from ralph.process.open_files import open_elsewhere, wait_for_exit
from ralph.process.owner_stamp import pid_namespace
from ralph.process.session_orphan_reaper import start_ticks_of

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = [
    "STATE_FOLDER",
    "Landing",
    "begin_landing",
    "closed_by_all",
    "landing_blocker",
    "only_recovery",
    "remove_leftover_locks",
    "unfinished_landings",
]

STATE_FOLDER: Final = "ralph-landing"
_RECORD: Final = ".landing.json"
_LOCK: Final = ".lock"
_JOURNAL: Final = ".done"
_YES: Final = "yes"
_FIELDS: Final = ("message", "pid", "started", "processes", "content_is_back")
_RECOVERY_LOCK: Final = "recovery.lock"
_LET_GIT_FINISH_SECONDS: Final = 2.0
_ENDINGS: Final[tuple[tuple[signal.Signals | None, float], ...]] = (
    (None, _LET_GIT_FINISH_SECONDS),
    (signal.SIGTERM, 3.0),
    (signal.SIGKILL, 5.0),
)
_DEAD: Final = (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD)


@dataclass
class Landing:
    folder: Path
    name: str
    message: str
    pid: int
    started: str
    processes: str
    content_is_back: bool = False

    @property
    def record(self) -> Path:
        return self.folder / f"{self.name}{_RECORD}"

    @property
    def lock(self) -> Path:
        return self.folder / f"{self.name}{_LOCK}"

    @property
    def journal(self) -> Path:
        return self.folder / f"{self.name}{_JOURNAL}"

    def note_that_content_is_back(self) -> None:
        self.content_is_back = True
        try:
            _write(self)
        except OSError as exc:
            logger.warning("{} could not be updated: {}", self.record, exc)

    def finish(self) -> None:
        try:
            for file in (self.record, self.journal, self.lock):
                file.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("this landing is settled, but its record could not be deleted: {}", exc)


@dataclass(frozen=True)
class _Holder:
    pid: int
    started: int | None
    program: str
    is_ralph: bool

    @property
    def is_git(self) -> bool:
        return self.program == "git" or self.program.startswith("git-")


@contextmanager
def _lock_file(path: Path) -> Iterator[int]:
    write_text_if_changed(DEFAULT_FILE_BACKEND, path, "")
    with path.open("rb") as handle:
        yield handle.fileno()


def _write(landing: Landing) -> None:
    fields = {
        "message": landing.message,
        "pid": str(landing.pid),
        "started": landing.started,
        "processes": landing.processes,
        "content_is_back": _YES if landing.content_is_back else "no",
    }
    atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        landing.record,
        json.dumps(fields),
        tmp_path=landing.record.with_suffix(".tmp"),
        encoding="utf-8",
    )


def _own(folder: Path, name: str, message: str) -> Landing:
    pid = os.getpid()
    return Landing(folder, name, message, pid, str(start_ticks_of(pid)), str(pid_namespace()))


@contextmanager
def begin_landing(root: Path, name: str, message: str) -> Iterator[tuple[Landing, int]]:
    git_dir = worktree_git_dir(root)
    if git_dir is None:
        raise RuntimeError(f"{root} has no readable .git, so nothing can be set aside safely")
    folder = git_dir / STATE_FOLDER
    folder.mkdir(exist_ok=True)
    landing = _own(folder, name, message)
    with _lock_file(landing.lock) as descriptor:
        take_lease_flock(descriptor)
        _write(landing)
        yield landing, descriptor


def _read(record: Path) -> Landing | None:
    try:
        fields = as_object_dict(loads_json(record.read_text(encoding="utf-8")))
        texts = {key: as_str(fields[key]) for key in _FIELDS}
        return Landing(
            record.parent,
            record.name.removesuffix(_RECORD),
            texts["message"],
            int(texts["pid"]),
            texts["started"],
            texts["processes"],
            content_is_back=texts["content_is_back"] == _YES,
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        logger.warning(
            "{} cannot be read ({}), so the work of that landing is not put back by itself",
            record,
            exc,
        )
        return None


def unfinished_landings(root: Path) -> list[Landing]:
    git_dir = worktree_git_dir(root)
    if git_dir is None:
        return []
    try:
        records = [
            (record.stat().st_mtime_ns, record)
            for record in (git_dir / STATE_FOLDER).glob(f"*{_RECORD}")
        ]
    except OSError as exc:
        logger.warning("could not look for uncommitted work of a killed run: {}", exc)
        return []
    return [found for _, record in sorted(records) if (found := _read(record)) is not None]


def _is_free(path: Path) -> bool:
    with path.open("rb") as handle:
        return take_lease_flock(handle.fileno())


def remove_leftover_locks(root: Path) -> None:
    git_dir = worktree_git_dir(root)
    if git_dir is None:
        return
    for lock in (git_dir / STATE_FOLDER).glob(f"*{_LOCK}"):
        name = lock.name.removesuffix(_LOCK)
        known = lock.name == _RECOVERY_LOCK or lock.with_name(f"{name}{_RECORD}").exists()
        try:
            if not known and _is_free(lock):
                lock.with_name(f"{name}{_JOURNAL}").unlink(missing_ok=True)
                lock.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("{} is left over and could not be deleted: {}", lock, exc)


def closed_by_all(path: Path) -> bool:
    if _is_free(path):
        return True
    wait_for_exit({pid for pid, _ in open_elsewhere(path)}, _LET_GIT_FINISH_SECONDS)
    return _is_free(path)


def _holds_lock(pid: int, descriptor: Path) -> bool:
    place = Path("/proc") / str(pid) / "fdinfo" / descriptor.name
    try:
        return "FLOCK" in place.read_text(encoding="utf-8")
    except OSError:
        return False


def _is_ralph(process: psutil.Process, program: str) -> bool:
    words = [Path(word).name for word in process.cmdline()[:3]]
    return program.startswith(("python", "pypy")) or any(w.startswith("ralph") for w in words)


def _program(process: psutil.Process) -> str:
    return Path(process.exe().removesuffix(" (deleted)")).name


def _holder(pid: int) -> _Holder | None:
    try:
        process = psutil.Process(pid)
        program = _program(process)
        is_ralph = _is_ralph(process, program)
        parent = process.parent()
        if parent is not None and not is_ralph:
            with contextlib.suppress(psutil.AccessDenied):
                is_ralph = _is_ralph(parent, _program(parent))
    except psutil.NoSuchProcess:
        return None
    except psutil.Error:
        return _Holder(pid, None, "", is_ralph=False)
    return _Holder(pid, start_ticks_of(pid), program, is_ralph)


def _holders(lock: Path) -> list[_Holder]:
    pids = {pid for pid, descriptor in open_elsewhere(lock) if _holds_lock(pid, descriptor)}
    return [found for pid in sorted(pids) if (found := _holder(pid)) is not None]


def _owner_lives(landing: Landing) -> bool:
    if str(start_ticks_of(landing.pid)) != landing.started:
        return False
    try:
        return psutil.Process(landing.pid).status() not in _DEAD
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return True


def _end(holder: _Holder, lock: Path, how: signal.Signals) -> None:
    try:
        process = os.pidfd_open(holder.pid)
    except OSError:
        return
    try:
        if holder in _holders(lock):
            logger.warning(
                "ending git process {}, left over from a stopped run, with {}", holder.pid, how.name
            )
            signal.pidfd_send_signal(process, how)
    except OSError as exc:
        logger.warning("git process {} could not be ended: {}", holder.pid, exc)
    finally:
        os.close(process)


def _still_running(landing: Landing) -> str:
    if landing.processes != str(pid_namespace()):
        return (
            f"a process outside this environment, for example in another container, still holds "
            f"{landing.lock}"
        )
    if _owner_lives(landing):
        return f"Ralph Workflow process {landing.pid} is still working in this folder"
    return ""


def _foreign(holders: list[_Holder]) -> str:
    for holder in holders:
        if holder.is_ralph:
            return f"process {holder.pid} ({holder.program}) belongs to a running Ralph Workflow"
        if not holder.program:
            return f"process {holder.pid} still works for it and cannot be identified"
    return ""


def _freed(landing: Landing, descriptor: int) -> str:
    gits: list[_Holder] = []
    for how, seconds in _ENDINGS:
        if take_lease_flock(descriptor):
            return ""
        holders = _holders(landing.lock)
        blocker = _still_running(landing) or _foreign(holders)
        if blocker:
            return blocker
        gits = [holder for holder in holders if holder.is_git]
        if holders and not gits:
            return ""
        if how is not None:
            for holder in gits:
                _end(holder, landing.lock, how)
        wait_for_exit([holder.pid for holder in gits], seconds)
    if take_lease_flock(descriptor):
        return ""
    if gits:
        return f"git process {gits[0].pid} cannot be ended"
    return f"an unknown process still holds {landing.lock}"


def landing_blocker(landing: Landing) -> str:
    own_environment = landing.processes == str(pid_namespace())
    if own_environment and landing.pid != os.getpid() and _owner_lives(landing):
        return _still_running(landing)
    with _lock_file(landing.lock) as descriptor:
        return _freed(landing, descriptor)


@contextmanager
def only_recovery(root: Path) -> Iterator[str]:
    git_dir = worktree_git_dir(root)
    if git_dir is None:
        yield ""
        return
    folder = git_dir / STATE_FOLDER
    lock = folder / _RECOVERY_LOCK
    with contextlib.ExitStack() as opening:
        failure = ""
        descriptor = -1
        try:
            folder.mkdir(exist_ok=True)
            descriptor = opening.enter_context(_lock_file(lock))
        except OSError as exc:
            failure = f"{lock} could not be opened: {exc}"
        if failure:
            yield failure if unfinished_landings(root) else ""
            return
        if take_lease_flock(descriptor):
            yield ""
            return
        pids = [str(holder.pid) for holder in _holders(lock)]
        if pids:
            yield f"process {', '.join(pids)} is already putting work back in this folder"
            return
        yield f"an unknown process still holds {lock}" if unfinished_landings(root) else ""
