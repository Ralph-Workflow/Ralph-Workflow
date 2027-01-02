from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.process.owner_stamp import (
    drop_owner_record_of_a_vanished_dir,
    drop_owner_stamp,
    owner_is_alive,
    owner_shares_our_process_ids,
    owner_was_here_before_the_last_restart,
    parsed_owner,
    read_owner_stamp,
    read_owner_start,
    remove_old_empty_folder,
    stamp_is_of_this_folder,
    stamp_owner,
    stamp_owner_namespace,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_DARWIN_SHORT_TEMP_ROOT: Final[Path] = Path("/private/tmp")
_POSIX_SHORT_TEMP_ROOT: Final[Path] = Path("/") / "tmp"
_MAX_ROOT_LENGTH: Final[int] = 32
_PREFIX: Final[str] = "ra"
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


def _reclaimed(candidate: Path, now: float) -> bool:
    try:
        stamp = read_owner_stamp(candidate)
    except (OSError, UnicodeError):
        return False
    owner = parsed_owner(stamp) if stamp is not None else None
    if owner is None:
        return remove_old_empty_folder(candidate, unchanged_since=now - _UNSTAMPED_GRACE_SECONDS)
    if owner_shares_our_process_ids(candidate):
        owner_is_gone = not owner_is_alive(owner, read_owner_start(candidate))
    else:
        owner_is_gone = owner_was_here_before_the_last_restart(candidate)
    if not owner_is_gone or not stamp_is_of_this_folder(candidate):
        return False
    return remove_private_tmpdir(candidate)


def sweep_abandoned_private_tmpdirs(root: Path | None = None, *, now: float | None = None) -> int:
    base = root or _default_root()
    moment = time.time() if now is None else now
    removed = 0
    try:
        entries = list(base.iterdir())
    except OSError:
        return 0
    for candidate in entries:
        drop_owner_record_of_a_vanished_dir(candidate, prefix=_PREFIX, name_length=_NAME_LENGTH)
        if len(candidate.name) != _NAME_LENGTH or not candidate.name.startswith(_PREFIX):
            continue
        if _reclaimed(candidate, moment):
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
    stamp_owner_namespace(tmpdir)
    stamp_owner(tmpdir)
    return tmpdir


def remove_private_tmpdir(tmpdir: Path) -> bool:
    for attempt in range(2):
        if attempt:
            with suppress(OSError):
                for _, _, _, fd in os.fwalk(tmpdir, follow_symlinks=False):
                    os.fchmod(fd, 0o700)
        shutil.rmtree(tmpdir, ignore_errors=True)
        if not DEFAULT_FILE_BACKEND.exists(tmpdir):
            drop_owner_stamp(tmpdir)
            return True
    logger.warning("agent temp dir {} could not be fully removed", tmpdir)
    return False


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
