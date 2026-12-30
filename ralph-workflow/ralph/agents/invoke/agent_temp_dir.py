from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Final

import psutil
from loguru import logger

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.process.session_orphan_reaper import start_ticks_of

if TYPE_CHECKING:
    from collections.abc import Iterator

_DARWIN_SHORT_TEMP_ROOT: Final[Path] = Path("/private/tmp")
_POSIX_SHORT_TEMP_ROOT: Final[Path] = Path("/") / "tmp"
_MAX_ROOT_LENGTH: Final[int] = 32
_PREFIX: Final[str] = "ra"
_OWNER_STAMP: Final[str] = ".ralph-owner"
_OWNER_START: Final[str] = ".ralph-owner-start"
_NAME_LENGTH: Final[int] = len(_PREFIX) + 8
_UNSTAMPED_GRACE_SECONDS: Final[float] = 12 * 3600.0
_SWEEP_INTERVAL_SECONDS: Final[float] = 600.0
_last_sweep: deque[tuple[str, float]] = deque(maxlen=16)
_sweep_lock = threading.Lock()


def _default_root() -> Path:
    if sys.platform == "darwin" and DEFAULT_FILE_BACKEND.exists(_DARWIN_SHORT_TEMP_ROOT):
        return _DARWIN_SHORT_TEMP_ROOT
    system_root = Path(tempfile.gettempdir())
    if len(str(system_root)) > _MAX_ROOT_LENGTH and DEFAULT_FILE_BACKEND.exists(
        _POSIX_SHORT_TEMP_ROOT
    ):
        return _POSIX_SHORT_TEMP_ROOT
    return system_root


def _owner_stamp() -> str:
    pid = os.getpid()
    try:
        started = psutil.Process(pid).create_time()
    except (psutil.Error, OSError):
        started = 0.0
    return f"{pid} {started:.3f}"


def _parsed_owner(stamp: str) -> tuple[int, float] | None:
    try:
        pid_text, started_text = stamp.split()
        return int(pid_text), float(started_text)
    except ValueError:
        return None


def _owner_is_alive(owner: tuple[int, float], start_record: str | None) -> bool:
    pid, started = owner
    ticks = start_ticks_of(pid)
    if ticks is not None and start_record == f"{pid} {ticks}":
        return True
    try:
        return abs(psutil.Process(pid).create_time() - started) < 1.0
    except psutil.NoSuchProcess:
        return False
    except (psutil.Error, OSError):
        return True


def _owner_stamp_outside(tmpdir: Path) -> Path:
    return tmpdir.parent / f".{tmpdir.name}{_OWNER_STAMP}"


def _owner_start_outside(tmpdir: Path) -> Path:
    return tmpdir.parent / f".{tmpdir.name}{_OWNER_START}"


def _read_owner_start(candidate: Path) -> str | None:
    try:
        return _owner_start_outside(candidate).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _read_owner_stamp(candidate: Path) -> str | None:
    for stamp_path in (_owner_stamp_outside(candidate), candidate / _OWNER_STAMP):
        try:
            return stamp_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
    return None


def _is_abandoned(candidate: Path, now: float) -> bool:
    try:
        stamp = _read_owner_stamp(candidate)
    except OSError:
        return False
    owner = _parsed_owner(stamp) if stamp is not None else None
    if owner is None:
        try:
            return now - candidate.stat().st_mtime > _UNSTAMPED_GRACE_SECONDS
        except OSError:
            return False
    return not _owner_is_alive(owner, _read_owner_start(candidate))


def _drop_owner_record_of_a_vanished_dir(entry: Path) -> None:
    name = entry.name
    suffix = next((end for end in (_OWNER_STAMP, _OWNER_START) if name.endswith(end)), None)
    if suffix is None or not name.startswith(f".{_PREFIX}"):
        return
    owned = entry.with_name(name[1 : -len(suffix)])
    if len(owned.name) == _NAME_LENGTH and not DEFAULT_FILE_BACKEND.exists(owned):
        entry.unlink(missing_ok=True)


def sweep_abandoned_private_tmpdirs(root: Path | None = None, *, now: float | None = None) -> int:
    base = root or _default_root()
    moment = time.time() if now is None else now
    removed = 0
    try:
        entries = list(base.iterdir())
    except OSError:
        return 0
    for candidate in entries:
        _drop_owner_record_of_a_vanished_dir(candidate)
        if (
            len(candidate.name) != _NAME_LENGTH
            or not candidate.name.startswith(_PREFIX)
            or candidate.is_symlink()
            or not candidate.is_dir()
        ):
            continue
        if _is_abandoned(candidate, moment):
            remove_private_tmpdir(candidate)
            removed += 1
    if removed:
        logger.info("reclaimed {} abandoned private temp dir(s) under {}", removed, base)
    return removed


def _sweep_if_due(base: Path) -> None:
    key = str(base)
    now = time.monotonic()
    with _sweep_lock:
        last = next((at for root, at in reversed(_last_sweep) if root == key), None)
        if last is not None and now - last < _SWEEP_INTERVAL_SECONDS:
            return
        _last_sweep.append((key, now))
    threading.Thread(
        target=sweep_abandoned_private_tmpdirs,
        args=(base,),
        name="ralph-private-tmpdir-sweep",
        daemon=True,
    ).start()


def create_private_tmpdir(root: Path | None = None) -> Path:
    base = root or _default_root()
    _sweep_if_due(base)
    tmpdir = Path(tempfile.mkdtemp(prefix=_PREFIX, dir=base))
    pid = os.getpid()
    ticks = start_ticks_of(pid)
    if ticks is not None:
        write_text_if_changed(DEFAULT_FILE_BACKEND, _owner_start_outside(tmpdir), f"{pid} {ticks}")
    write_text_if_changed(DEFAULT_FILE_BACKEND, _owner_stamp_outside(tmpdir), _owner_stamp())
    return tmpdir


def remove_private_tmpdir(tmpdir: Path) -> None:
    shutil.rmtree(tmpdir, ignore_errors=True)
    if DEFAULT_FILE_BACKEND.exists(tmpdir):
        logger.warning("agent temp dir {} could not be fully removed", tmpdir)
        return
    _owner_stamp_outside(tmpdir).unlink(missing_ok=True)
    _owner_start_outside(tmpdir).unlink(missing_ok=True)


_REUSABLE_BUILD_SERVERS_THAT_OUTLIVE_A_RUN_OFF: Final[dict[str, str]] = {
    "MSBUILDDISABLENODEREUSE": "1",
}


def contained_run_env(tmpdir: Path | str) -> dict[str, str]:
    location = str(tmpdir)
    return {
        **_REUSABLE_BUILD_SERVERS_THAT_OUTLIVE_A_RUN_OFF,
        "TMPDIR": location,
        "TMP": location,
        "TEMP": location,
    }


@contextmanager
def private_agent_tmpdir(root: Path | None = None) -> Iterator[Path]:
    tmpdir = create_private_tmpdir(root)
    try:
        yield tmpdir
    finally:
        remove_private_tmpdir(tmpdir)


__all__ = [
    "contained_run_env",
    "create_private_tmpdir",
    "private_agent_tmpdir",
    "remove_private_tmpdir",
    "sweep_abandoned_private_tmpdirs",
]
