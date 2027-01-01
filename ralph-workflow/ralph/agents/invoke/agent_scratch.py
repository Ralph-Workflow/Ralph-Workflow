from __future__ import annotations

import re
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

SCRATCH_DIR_ENV: Final[str] = "RALPH_SCRATCH_DIR"
SCRATCH_RELPATH: Final[Path] = Path(".agent") / "scratch"
_NEVER_RECLAIMED: Final[frozenset[str]] = frozenset({".git", "tmp"})
_POSIX_TEMP_ROOT: Final[Path] = Path("/") / "tmp"
_RALPH_PRIVATE_PREFIX: Final[str] = "ra"
_RALPH_PRIVATE_NAME_LENGTH: Final[int] = len(_RALPH_PRIVATE_PREFIX) + 8
_RALPH_OWNER_STAMP: Final[str] = ".ralph-owner"
_PATH_NAME_RUN: Final[re.Pattern[str]] = re.compile(r"[\w.-]*")
_TARGET_DIR_REFERENCE: Final[re.Pattern[str]] = re.compile(
    r"(?:--target-dir(?:=|\s+)|CARGO_TARGET_DIR=)(?:\\?[\"'])?([^\s\"'`),;|&\\]+)"
)


def scratch_dir(workspace_root: Path) -> Path:
    return workspace_root / SCRATCH_RELPATH


def scratch_env(workspace_root: Path | None) -> dict[str, str]:
    if workspace_root is None:
        return {}
    directory = scratch_dir(workspace_root)
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        return {}
    return {SCRATCH_DIR_ENV: str(directory)}


def default_temp_roots() -> tuple[Path, ...]:
    if sys.platform == "win32" or not _POSIX_TEMP_ROOT.is_dir():
        return ()
    return (_POSIX_TEMP_ROOT.resolve(),)


def reclaimable_location(path: Path, workspace_root: Path, roots: Iterable[Path]) -> bool:
    resolved = path.resolve()
    workspace = workspace_root.resolve()
    if resolved == workspace or resolved in workspace.parents:
        return False
    if resolved.is_relative_to(workspace):
        return resolved.relative_to(workspace).parts[0] not in _NEVER_RECLAIMED
    return any(resolved != root and resolved.is_relative_to(root) for root in roots)


def _spellings(root: Path) -> tuple[str, ...]:
    spellings = {str(root)}
    if sys.platform != "win32" and _POSIX_TEMP_ROOT.resolve() == root:
        spellings.add(str(_POSIX_TEMP_ROOT))
    return tuple(sorted(spellings))


def _leading_run(text: str, start: int = 0) -> str:
    run = _PATH_NAME_RUN.match(text, start)
    return "" if run is None else run.group()


def _mentioned_names(transcript: str, directory: str, names: Iterable[str]) -> frozenset[str]:
    by_run: dict[str, dict[int, set[str]]] = {}
    for name in names:
        by_run.setdefault(_leading_run(name), {}).setdefault(len(name), set()).add(name)
    mentioned: set[str] = set()
    prefix = f"{directory}/"
    at = transcript.find(prefix) if by_run else -1
    while at >= 0:
        start = at + len(prefix)
        for length, candidates in by_run.get(_leading_run(transcript, start), {}).items():
            end = start + length
            spelled = transcript[start:end]
            if spelled in candidates and not _leading_run(transcript, end):
                mentioned.add(spelled)
        at = transcript.find(prefix, at + 1)
    return frozenset(mentioned)


def _is_ralph_private_tmpdir(entry: Path) -> bool:
    name = entry.name
    return (
        len(name) == _RALPH_PRIVATE_NAME_LENGTH
        and name.startswith(_RALPH_PRIVATE_PREFIX)
        and entry.with_name(f".{name}{_RALPH_OWNER_STAMP}").exists()
    )


def _entries(root: Path) -> frozenset[Path] | None:
    try:
        return frozenset(entry for entry in root.iterdir() if not entry.name.startswith("."))
    except OSError:
        return None


def _born_at_or_after(path: Path, moment: float) -> bool:
    try:
        status = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(status.st_mode) or not stat.S_ISDIR(status.st_mode):
        return False
    birthtime: object = getattr(status, "st_birthtime", None)
    return isinstance(birthtime, float) and birthtime >= moment and sys.platform == "darwin"


def _named_target_dirs(transcript: str, workspace_root: Path) -> tuple[Path, ...]:
    named: list[Path] = []
    for match in _TARGET_DIR_REFERENCE.finditer(transcript):
        reference: object = match.group(1)
        if not isinstance(reference, str):
            continue
        candidate = Path(reference).expanduser()
        path = candidate if candidate.is_absolute() else workspace_root / candidate
        if path not in named:
            named.append(path)
    return tuple(named)


@dataclass(frozen=True)
class TempRootCensus:
    started_at: float
    roots: tuple[Path, ...]
    present: Mapping[Path, frozenset[Path]]

    @classmethod
    def take(
        cls, roots: tuple[Path, ...] | None = None, now: float | None = None
    ) -> TempRootCensus:
        chosen = default_temp_roots() if roots is None else roots
        listed = ((root, _entries(root)) for root in chosen)
        present = {root: entries for root, entries in listed if entries is not None}
        return cls(started_at=time.time() if now is None else now, roots=chosen, present=present)

    def claimed_by(self, transcript: str, workspace_root: Path) -> tuple[Path, ...]:
        if not transcript:
            return ()
        claimed: list[Path] = []
        for root, present in self.present.items():
            new = [
                entry
                for entry in sorted((_entries(root) or frozenset()) - present)
                if not _is_ralph_private_tmpdir(entry)
            ]
            names = {entry.name for entry in new}
            mentioned = frozenset[str]().union(
                *(_mentioned_names(transcript, spelling, names) for spelling in _spellings(root))
            )
            claimed.extend(entry for entry in new if entry.name in mentioned)
        for target_dir in _named_target_dirs(transcript, workspace_root):
            if (
                target_dir not in claimed
                and _born_at_or_after(target_dir, self.started_at)
                and reclaimable_location(target_dir, workspace_root, self.roots)
            ):
                claimed.append(target_dir)
        return tuple(claimed)


__all__ = [
    "SCRATCH_DIR_ENV",
    "SCRATCH_RELPATH",
    "TempRootCensus",
    "default_temp_roots",
    "reclaimable_location",
    "scratch_dir",
    "scratch_env",
]
