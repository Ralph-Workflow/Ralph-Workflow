from __future__ import annotations

import os
import signal
import sys
import time
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

import psutil
from loguru import logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

__all__ = [
    "PROCESS_SCOPE_ENV",
    "processes_of_session",
    "reap_attempt_cgroup_leaks",
    "reap_detached_leaks_in",
    "reap_marked_processes",
    "reap_scope_orphans",
    "reap_session_orphans",
    "reaped_process_scope",
]

_SESSION_ENV = b"MCP_SESSION_ID="
PROCESS_SCOPE_ENV = "RALPH_PROCESS_SCOPE"
_SCOPE_ENV = PROCESS_SCOPE_ENV.encode() + b"="
_OWNER_ENV = b"RALPH_MCP_OWNER_PID="
_POLL_SECONDS = 0.1
_START_TIME_FIELD = 19
_START_TIME_RESOLUTION_SECONDS = 0.01
_CGROUP_ROOT = Path("/sys/fs/cgroup")


def _default_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return not _has_exited(pid)


def _has_exited(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True
    except (psutil.Error, OSError, SystemError):
        return False


def _pids(proc_root: Path) -> list[int]:
    try:
        return [int(entry.name) for entry in proc_root.iterdir() if entry.name.isdigit()]
    except OSError:
        return []


_PROC_READ_CHUNK = 65536


def _read_proc_file(proc_root: Path, pid: int, name: str) -> bytes | None:
    try:
        descriptor = os.open(f"{proc_root}/{pid}/{name}", os.O_RDONLY)
    except OSError:
        return None
    chunks: list[bytes] = []
    try:
        while chunk := os.read(descriptor, _PROC_READ_CHUNK):
            chunks.append(chunk)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    return b"".join(chunks)


def _carries_session(proc_root: Path, pid: int, session: bytes, owner: bytes | None) -> bool:
    raw = _read_proc_file(proc_root, pid, "environ")
    if raw is None or session not in raw:
        return False
    variables = raw.split(b"\0")
    if session not in variables:
        return False
    if owner is None:
        return True
    owners = [variable for variable in variables if variable.startswith(_OWNER_ENV)]
    return not owners or owner in owners


def _stat_fields(proc_root: Path, pid: int) -> list[str]:
    raw = _read_proc_file(proc_root, pid, "stat")
    if raw is None:
        return []
    return raw.decode("utf-8", errors="replace").rpartition(")")[2].split()


def _parent_of(proc_root: Path, pid: int) -> int | None:
    fields = _stat_fields(proc_root, pid)
    return int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else None


def _started_at(fields: list[str]) -> int | None:
    return (
        int(fields[_START_TIME_FIELD])
        if len(fields) > _START_TIME_FIELD and fields[_START_TIME_FIELD].isdigit()
        else None
    )


def start_ticks_of(pid: int, proc_root: Path = Path("/proc")) -> int | None:
    return _started_at(_stat_fields(proc_root, pid))


def boot_ticks_now(proc_root: Path = Path("/proc")) -> int | None:
    try:
        uptime = float((proc_root / "uptime").read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return None
    return int(uptime * os.sysconf("SC_CLK_TCK"))


def processes_of_session(
    session_id: str, *, proc_root: Path = Path("/proc")
) -> dict[int, str] | None:
    if not proc_root.is_dir():
        return None
    session = _SESSION_ENV + session_id.encode()
    found: dict[int, str] = {}
    for pid in _pids(proc_root):
        environment = _read_proc_file(proc_root, pid, "environ")
        if environment is None or session not in environment.split(b"\0"):
            continue
        name = _read_proc_file(proc_root, pid, "comm")
        found[pid] = "" if name is None else name.decode("utf-8", errors="replace").strip()
    return found


def _psutil_process_table(
    marker_name: str, session_id: str, owner_pid: int | None
) -> tuple[dict[int, int | None], list[int]]:
    parents: dict[int, int | None] = {}
    roots: list[int] = []
    wanted_owner = str(owner_pid)
    for process in psutil.process_iter():
        try:
            pid = process.pid
            parents[pid] = process.ppid()
            environment = process.environ()
        except (psutil.Error, OSError, SystemError):
            continue
        if environment.get(marker_name) == session_id and (
            owner_pid is None
            or environment.get("RALPH_MCP_OWNER_PID", wanted_owner) == wanted_owner
        ):
            roots.append(pid)
    return parents, roots


def _with_descendants(roots: Iterable[int], parents: dict[int, int | None]) -> set[int]:
    children: dict[int, list[int]] = {}
    for pid, parent in parents.items():
        if parent is not None:
            children.setdefault(parent, []).append(pid)
    found: set[int] = set()
    pending = list(roots)
    while pending:
        pid = pending.pop()
        if pid in found:
            continue
        found.add(pid)
        pending.extend(children.get(pid, ()))
    return found


def _protected(parents: dict[int, int | None]) -> set[int]:
    protected: set[int] = set()
    pid: int | None = os.getpid()
    while pid is not None and pid > 1 and pid not in protected:
        protected.add(pid)
        pid = parents.get(pid)
    return protected


def reap_session_orphans(
    session_id: str,
    *,
    owner_pid: int,
    proc_root: Path = Path("/proc"),
    signal_fn: Callable[[int, int], None] = os.kill,
    alive_fn: Callable[[int], bool] = _default_alive,
    sleep: Callable[[float], None] = time.sleep,
    grace_seconds: float = 5.0,
) -> int:
    return _reap(
        _SESSION_ENV,
        session_id,
        owner_pid=owner_pid,
        proc_root=proc_root,
        signal_fn=signal_fn,
        alive_fn=alive_fn,
        sleep=sleep,
        grace_seconds=grace_seconds,
    )


def reap_scope_orphans(
    scope_id: str,
    *,
    owner_pid: int,
    proc_root: Path = Path("/proc"),
    signal_fn: Callable[[int, int], None] = os.kill,
    alive_fn: Callable[[int], bool] = _default_alive,
    sleep: Callable[[float], None] = time.sleep,
    grace_seconds: float = 5.0,
    started_after_ticks: int | None = None,
) -> int:
    return _reap(
        _SCOPE_ENV,
        scope_id,
        owner_pid=owner_pid,
        proc_root=proc_root,
        signal_fn=signal_fn,
        alive_fn=alive_fn,
        sleep=sleep,
        grace_seconds=grace_seconds,
        started_after_ticks=started_after_ticks,
    )


def reap_marked_processes(
    marker_name: str,
    *,
    started_after_ticks: int | None,
    proc_root: Path = Path("/proc"),
    signal_fn: Callable[[int, int], None] = os.kill,
    alive_fn: Callable[[int], bool] = _default_alive,
) -> int:
    return _reap(
        marker_name.encode() + b"=",
        "1",
        owner_pid=None,
        proc_root=proc_root,
        signal_fn=signal_fn,
        alive_fn=alive_fn,
        started_after_ticks=started_after_ticks,
        description="a test run",
    )


def _may_belong_to_scope(fields: list[str], started_after_ticks: int | None) -> bool:
    if started_after_ticks is None:
        return True
    started = _started_at(fields)
    return started is None or started >= started_after_ticks


def _reap(
    marker: bytes,
    session_id: str,
    *,
    owner_pid: int | None,
    proc_root: Path = Path("/proc"),
    signal_fn: Callable[[int, int], None] = os.kill,
    alive_fn: Callable[[int], bool] = _default_alive,
    sleep: Callable[[float], None] = time.sleep,
    grace_seconds: float = 5.0,
    started_after_ticks: int | None = None,
    description: str | None = None,
) -> int:
    if not session_id:
        return 0
    if proc_root.is_dir():
        session = marker + session_id.encode()
        owner = None if owner_pid is None else _OWNER_ENV + str(owner_pid).encode()
        pids = _pids(proc_root)
        stats = {pid: _stat_fields(proc_root, pid) for pid in pids}
        parents = {
            pid: int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else None
            for pid, fields in stats.items()
        }
        roots = [
            pid
            for pid in pids
            if _may_belong_to_scope(stats[pid], started_after_ticks)
            and _carries_session(proc_root, pid, session, owner)
        ]
    else:
        parents, roots = _psutil_process_table(
            marker.decode().removesuffix("="), session_id, owner_pid
        )
    targets = _with_descendants(roots, parents) - _protected(parents)
    return _terminate(
        targets,
        description=description or f"ended agent session {session_id}",
        signal_fn=signal_fn,
        alive_fn=alive_fn,
        sleep=sleep,
        grace_seconds=grace_seconds,
    )


def _terminate(
    targets: set[int],
    *,
    description: str,
    signal_fn: Callable[[int, int], None],
    alive_fn: Callable[[int], bool],
    sleep: Callable[[float], None],
    grace_seconds: float,
) -> int:
    if not targets:
        return 0
    for pid in sorted(targets):
        try:
            signal_fn(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            continue
    waited = 0.0
    survivors = [pid for pid in targets if alive_fn(pid)]
    while survivors and waited < grace_seconds:
        sleep(_POLL_SECONDS)
        waited += _POLL_SECONDS
        survivors = [pid for pid in survivors if alive_fn(pid)]
    for pid in survivors:
        try:
            signal_fn(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            continue
    logger.warning(
        "reaped {} process(es) left running by {} ({} needed SIGKILL)",
        len(targets),
        description,
        len(survivors),
    )
    return len(targets)


def _own_cgroup_procs(proc_root: Path) -> Path | None:
    raw = _read_proc_file(proc_root, os.getpid(), "cgroup")
    if raw is None:
        return None
    for line in raw.decode(errors="replace").splitlines():
        if line.startswith("0::"):
            return _CGROUP_ROOT / line.removeprefix("0::").lstrip("/") / "cgroup.procs"
    return None


def _descends_from(pid: int, ancestor: int, parents: dict[int, int | None]) -> bool:
    seen: set[int] = set()
    current: int | None = parents.get(pid)
    while current is not None and current not in seen:
        if current == ancestor:
            return True
        seen.add(current)
        current = parents.get(current)
    return False


def _cgroup_members(path: Path) -> list[int]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    return [int(token) for token in text.split() if token.isdigit()]


def _left_by_attempt(proc_root: Path, pid: int, scope_marker: bytes) -> bool:
    raw = _read_proc_file(proc_root, pid, "environ")
    if raw is None:
        return True
    return scope_marker in raw.split(b"\0")


def reap_attempt_cgroup_leaks(
    scope_id: str,
    *,
    started_after_ticks: int | None,
    owner_pid: int,
    cgroup_procs: Path | None = None,
    proc_root: Path = Path("/proc"),
    signal_fn: Callable[[int, int], None] = os.kill,
    alive_fn: Callable[[int], bool] = _default_alive,
    sleep: Callable[[float], None] = time.sleep,
    grace_seconds: float = 5.0,
) -> int:
    if not scope_id or started_after_ticks is None:
        return 0
    members_path = cgroup_procs if cgroup_procs is not None else _own_cgroup_procs(proc_root)
    if members_path is None:
        return 0
    pids = _cgroup_members(members_path)
    stats = {pid: _stat_fields(proc_root, pid) for pid in pids}
    parents = {
        pid: int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else None
        for pid, fields in stats.items()
    }
    scope_marker = _SCOPE_ENV + scope_id.encode()
    members = set(pids)
    leaked: set[int] = set()
    for pid in pids:
        if pid == owner_pid or _descends_from(pid, owner_pid, parents):
            continue
        parent = parents.get(pid)
        if parent is not None and parent != 1 and parent in members:
            continue
        started = _started_at(stats[pid])
        if started is None or started < started_after_ticks:
            continue
        if _left_by_attempt(proc_root, pid, scope_marker):
            leaked.add(pid)
    in_cgroup = {pid: parent for pid, parent in parents.items() if pid in members}
    return _terminate(
        _with_descendants(leaked, in_cgroup) - _protected(parents),
        description=f"agent scope {scope_id} outside Ralph's process tree",
        signal_fn=signal_fn,
        alive_fn=alive_fn,
        sleep=sleep,
        grace_seconds=grace_seconds,
    )


def _within(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def _boot_time_lost_to_rounding() -> float:
    if sys.platform == "linux":
        return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME) - psutil.boot_time()
    else:
        return 0.0


def _detached_leaks(
    roots: tuple[Path, ...], started_after: float, scope_id: str | None
) -> tuple[dict[int, int | None], set[int]]:
    uid = os.getuid()
    parents: dict[int, int | None] = {}
    leaked: set[int] = set()
    lost = _boot_time_lost_to_rounding()
    earliest = started_after - _START_TIME_RESOLUTION_SECONDS
    for process in psutil.process_iter():
        try:
            pid = process.pid
            parents[pid] = process.ppid()
            if parents[pid] != 1 or process.uids().real != uid:
                continue
            if process.create_time() + lost < earliest:
                continue
            scope = process.environ().get(PROCESS_SCOPE_ENV)
            if scope is not None and scope != scope_id:
                continue
            cwd = Path(process.cwd())
        except (psutil.Error, OSError, SystemError, ValueError):
            continue
        if _within(cwd, roots):
            leaked.add(pid)
    return parents, leaked


def reap_detached_leaks_in(
    roots: Iterable[Path],
    *,
    started_after: float,
    scope_id: str | None = None,
    signal_fn: Callable[[int, int], None] = os.kill,
    alive_fn: Callable[[int], bool] = _default_alive,
    sleep: Callable[[float], None] = time.sleep,
    grace_seconds: float = 5.0,
) -> int:
    resolved = tuple(root.resolve() for root in roots)
    if not resolved:
        return 0
    parents, leaked = _detached_leaks(resolved, started_after, scope_id)
    return _terminate(
        _with_descendants(leaked, parents) - _protected(parents),
        description="an agent attempt, detached in its workspace or scratch",
        signal_fn=signal_fn,
        alive_fn=alive_fn,
        sleep=sleep,
        grace_seconds=grace_seconds,
    )


@contextmanager
def reaped_process_scope(prefix: str, *, owner_pid: int) -> Iterator[dict[str, str]]:
    scope = f"{prefix}-{uuid.uuid4().hex[:12]}"
    opened_at = boot_ticks_now()
    started_after = opened_at - 1 if opened_at is not None else None
    try:
        yield {PROCESS_SCOPE_ENV: scope}
    finally:
        with suppress(OSError, RuntimeError, ValueError):
            reap_scope_orphans(scope, owner_pid=owner_pid, started_after_ticks=started_after)
        with suppress(OSError, RuntimeError, ValueError):
            reap_attempt_cgroup_leaks(scope, started_after_ticks=started_after, owner_pid=owner_pid)
