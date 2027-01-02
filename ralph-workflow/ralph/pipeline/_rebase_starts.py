from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._held_back_state import worktree_git_dir
from ralph.git.kept_versions import KEPT_FOR
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND, FileBackend
from ralph.mcp.artifacts.idempotent_write import atomic_write_bytes_if_changed

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.pipeline.auto_integrate_record import IntegrationRecord

__all__ = ["RebaseStart", "forget_rebase_starts", "note_rebase_start", "open_rebase_starts"]

_FILE_NAME: Final = "ralph-rebase-starts.json"


@dataclass(frozen=True, slots=True)
class RebaseStart:
    since: str
    resolved_to_nothing: tuple[str, ...] = ()


def note_rebase_start(
    root: Path, record: IntegrationRecord, *, backend: FileBackend = DEFAULT_FILE_BACKEND
) -> None:
    path = _file_of(root)
    if (
        path is None
        or record.phase != "integrating"
        or record.operation_kind != "feature_integrate"
        or not record.pre_feature_sha
    ):
        return
    starts = open_rebase_starts(root, backend=backend)
    today = _today().isoformat()
    known = starts.get(record.pre_feature_sha, RebaseStart(since=today))
    noted = known.resolved_to_nothing
    new = tuple(stop for stop in record.stops_resolved_to_nothing if stop not in noted)
    starts[record.pre_feature_sha] = RebaseStart(known.since, (*noted, *new))
    _write(path, starts, backend)


def open_rebase_starts(
    root: Path, *, backend: FileBackend = DEFAULT_FILE_BACKEND
) -> dict[str, RebaseStart]:
    path = _file_of(root)
    if path is None or not backend.exists(path):
        return {}
    oldest = _today() - KEPT_FOR
    try:
        data: object = json.loads(backend.read_text(path, encoding="utf-8"))
        found = _parsed(data)
        return {
            sha: start for sha, start in found.items() if date.fromisoformat(start.since) >= oldest
        }
    except (TypeError, ValueError) as exc:
        logger.warning(
            "{} cannot be read, so Ralph no longer knows which rebases it began here: {}", path, exc
        )
        return {}


def forget_rebase_starts(root: Path, done: frozenset[str]) -> None:
    path = _file_of(root)
    starts = open_rebase_starts(root)
    if path is not None and not done.isdisjoint(starts):
        left = {sha: start for sha, start in starts.items() if sha not in done}
        _write(path, left, DEFAULT_FILE_BACKEND)


def _parsed(data: object) -> dict[str, RebaseStart]:
    if not isinstance(data, dict):
        raise TypeError("it is not a list of commits")
    found: dict[str, RebaseStart] = {}
    entries: dict[object, object] = {**data}
    for sha, entry in entries.items():
        if not isinstance(entry, list):
            raise TypeError("an entry is incomplete")
        parts: list[object] = [*entry]
        since, *noted = (str(part) for part in parts)
        found[str(sha)] = RebaseStart(since, tuple(noted))
    return found


def _write(path: Path, starts: dict[str, RebaseStart], backend: FileBackend) -> None:
    content = {sha: [start.since, *start.resolved_to_nothing] for sha, start in starts.items()}
    atomic_write_bytes_if_changed(
        backend,
        path,
        json.dumps(content, indent=1).encode("utf-8"),
        tmp_path=path.with_suffix(".staging"),
        sync_directory=True,
    )


def _file_of(root: Path) -> Path | None:
    git_dir = worktree_git_dir(root)
    return None if git_dir is None or not git_dir.is_dir() else git_dir / _FILE_NAME


def _today() -> date:
    return datetime.now(UTC).date()
