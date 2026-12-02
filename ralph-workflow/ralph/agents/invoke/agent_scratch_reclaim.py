from __future__ import annotations

import json
import stat
import threading
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from loguru import logger

from ralph.agents.invoke.agent_scratch import (
    TempRootCensus,
    default_temp_roots,
    reclaimable_location,
    scratch_dir,
)
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterable

QUIET_SECONDS: Final[float] = 2 * 3600.0
CLAIMS_RELPATH: Final[Path] = Path(".agent") / "scratch_claims.json"
_RECLAIM_INTERVAL_SECONDS: Final[float] = 600.0
_claims_lock = threading.Lock()
_last_reclaim: deque[tuple[str, float]] = deque(maxlen=16)


def _claims_path(workspace_root: Path) -> Path:
    return workspace_root / CLAIMS_RELPATH


def _read_claims(workspace_root: Path) -> list[Path]:
    path = _claims_path(workspace_root)
    try:
        decoded = cast("object", json.loads(DEFAULT_FILE_BACKEND.read_text(path, encoding="utf-8")))
    except (OSError, ValueError):
        return []
    if not isinstance(decoded, list):
        return []
    return [Path(item) for item in cast("list[object]", decoded) if isinstance(item, str)]


def _write_claims(workspace_root: Path, claims: Iterable[Path]) -> None:
    path = _claims_path(workspace_root)
    names: list[str] = sorted({str(claim) for claim in claims})
    atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        path,
        json.dumps(names),
        tmp_path=path.with_name(f".{path.name}.tmp"),
        prepare_write=lambda: path.parent.mkdir(parents=True, exist_ok=True),
    )


def scratch_claims(workspace_root: Path) -> tuple[Path, ...]:
    with _claims_lock:
        return tuple(_read_claims(workspace_root))


def record_scratch_claims(workspace_root: Path, claims: Iterable[Path]) -> None:
    new = [Path(claim) for claim in claims]
    if not new:
        return
    with _claims_lock:
        _write_claims(workspace_root, [*_read_claims(workspace_root), *new])
    logger.info(
        "agent scratch outside Ralph's temp dir will be reclaimed once unused: {}",
        ", ".join(str(claim) for claim in new),
    )


def _written_since(path: Path, cutoff: float) -> bool:
    pending = [path]
    while pending:
        current = pending.pop()
        try:
            status = current.lstat()
        except OSError:
            continue
        if status.st_mtime >= cutoff:
            return True
        if stat.S_ISDIR(status.st_mode):
            try:
                pending.extend(current.iterdir())
            except OSError:
                continue
    return False


def _remove(path: Path, confinement: FsWorkspace) -> bool:
    try:
        confinement.delete(str(path), recursive=True)
    except (OSError, ValueError) as error:
        logger.debug("agent scratch {} was not reclaimed: {}", path, error)
    return not DEFAULT_FILE_BACKEND.exists(path) and not path.is_symlink()


def _scratch_entries(workspace_root: Path) -> list[Path]:
    try:
        return sorted(scratch_dir(workspace_root).iterdir())
    except OSError:
        return []


def reclaim_unused_scratch(
    workspace_root: Path,
    *,
    now: float | None = None,
    quiet_seconds: float = QUIET_SECONDS,
    roots: tuple[Path, ...] | None = None,
) -> int:
    cutoff = (time.time() if now is None else now) - quiet_seconds
    temp_roots = default_temp_roots() if roots is None else roots
    claims = scratch_claims(workspace_root)
    confinement = FsWorkspace(workspace_root, allowed_roots=(workspace_root, *temp_roots))
    settled: set[Path] = set()
    removed = 0
    for candidate in (*claims, *_scratch_entries(workspace_root)):
        if not DEFAULT_FILE_BACKEND.exists(candidate) and not candidate.is_symlink():
            settled.add(candidate)
            continue
        if candidate in claims and not reclaimable_location(candidate, workspace_root, temp_roots):
            settled.add(candidate)
            continue
        if _written_since(candidate, cutoff):
            continue
        if _remove(candidate, confinement):
            settled.add(candidate)
            removed += 1
    if settled.intersection(claims):
        try:
            with _claims_lock:
                _write_claims(
                    workspace_root,
                    [claim for claim in _read_claims(workspace_root) if claim not in settled],
                )
        except OSError as error:
            logger.debug("agent scratch ledger for {} was not updated: {}", workspace_root, error)
    if removed:
        logger.info("reclaimed {} unused agent scratch location(s) for {}", removed, workspace_root)
    return removed


def _reclaim_if_due(workspace_root: Path, roots: tuple[Path, ...]) -> None:
    key = str(workspace_root)
    moment = time.monotonic()
    with _claims_lock:
        last = next((at for root, at in reversed(_last_reclaim) if root == key), None)
        if last is not None and moment - last < _RECLAIM_INTERVAL_SECONDS:
            return
        _last_reclaim.append((key, moment))
    threading.Thread(
        target=lambda: reclaim_unused_scratch(workspace_root, roots=roots),
        name="ralph-agent-scratch-reclaim",
        daemon=True,
    ).start()


def settle_attempt_scratch(
    workspace_root: Path | None, census: TempRootCensus, transcript: str
) -> tuple[Path, ...]:
    if workspace_root is None:
        return ()
    claimed = census.claimed_by(transcript, workspace_root)
    try:
        record_scratch_claims(workspace_root, claimed)
    except OSError as error:
        logger.warning("could not record agent scratch for later reclaim: {}", error)
    _reclaim_if_due(workspace_root, census.roots)
    return claimed


__all__ = [
    "CLAIMS_RELPATH",
    "QUIET_SECONDS",
    "reclaim_unused_scratch",
    "record_scratch_claims",
    "scratch_claims",
    "settle_attempt_scratch",
]
