from __future__ import annotations

import os
import re
from contextlib import suppress
from contextvars import ContextVar
from pathlib import Path

_LOCK_PATH_PATTERN = re.compile(r"Unable to create '(.+?\.lock)'", re.IGNORECASE)

_KNOWN_GIT_LOCK_NAMES = frozenset(
    {
        "index.lock",
        "HEAD.lock",
        "packed-refs.lock",
        "config.lock",
        "shallow.lock",
        "ORIG_HEAD.lock",
        "MERGE_HEAD.lock",
        "FETCH_HEAD.lock",
    }
)
_CONFIG_LOCK_PATTERN = re.compile(r"could not lock config file (.+?): File exists", re.IGNORECASE)
_GIT_DIR_MARKERS = ("refs", "logs", "objects", "modules")


_STRUCTURAL_LOCK_DIRS = frozenset({"refs", "logs", "modules", "worktrees"})
_lock_base_dir: ContextVar[Path | None] = ContextVar("ralph_git_lock_base_dir", default=None)


def _is_inside_git_dir(path: Path) -> bool:
    if ".git" in path.parts:
        return True
    for ancestor in list(path.parents)[:6]:
        if (ancestor / "HEAD").is_file() and (
            (ancestor / "objects").is_dir() or (ancestor / "commondir").is_file()
        ):
            return True
    return False


_RALPH_INTEGRATION_LOCK_NAME = "ralph-auto-integrate.lock"

_RALPH_LEASE_LOCK_NAME = "agent-lease.lock"


def _is_ralph_lock(path: Path) -> bool:
    if path.name == _RALPH_LEASE_LOCK_NAME and path.parent.name == "ralph":
        return True
    git_dir = _gitdir_for_lock(path)
    if path.parent == git_dir:
        return path.name == _RALPH_INTEGRATION_LOCK_NAME
    return path.is_relative_to(git_dir / "ralph")


def _lock_path_is_reapable(lock_path: Path) -> bool:
    well_formed = (
        lock_path.is_absolute()
        and ".." not in lock_path.parts
        and lock_path.name.endswith(".lock")
        and not _is_ralph_lock(lock_path)
    )
    if not well_formed:
        return False
    try:
        if lock_path.is_symlink():
            return False
        real = Path(os.path.realpath(lock_path.parent)) / lock_path.name
    except OSError:
        return False
    if not _is_inside_git_dir(real):
        return False
    if lock_path.name in _KNOWN_GIT_LOCK_NAMES:
        return True
    return bool(_STRUCTURAL_LOCK_DIRS & set(real.parts))


def _parse_lock_path_from_error(error_text: str, base_dir: Path | None = None) -> Path | None:
    match = _LOCK_PATH_PATTERN.search(error_text)
    if match is not None:
        candidate = Path(match.group(1))
    else:
        config_match = _CONFIG_LOCK_PATTERN.search(error_text)
        if config_match is None:
            return None
        config_path: str = config_match[1]
        candidate = Path(config_path.strip().strip("'\"") + ".lock")
    if not candidate.is_absolute():
        base = base_dir if base_dir is not None else _lock_base_dir.get()
        if base is None:
            return None
        candidate = base / candidate
    return candidate if _lock_path_is_reapable(candidate) else None


def _gitdir_for_lock(lock_path: Path) -> Path:
    parts = lock_path.parts
    if ".git" in parts:
        dot_git = len(parts) - 1 - parts[::-1].index(".git")
        if parts[dot_git + 1 : dot_git + 2] == ("worktrees",) and len(parts) > dot_git + 3:
            return Path(*parts[: dot_git + 3])
        return Path(*parts[: dot_git + 1])
    marker_indexes = [parts.index(m) for m in _GIT_DIR_MARKERS if m in parts]
    if not marker_indexes:
        return lock_path.parent
    return Path(*parts[: min(marker_indexes)])


def names_a_lock_file(error_text: str) -> bool:
    return bool(_LOCK_PATH_PATTERN.search(error_text) or _CONFIG_LOCK_PATTERN.search(error_text))


def _walk_locks(base: Path) -> list[Path]:
    found: list[Path] = []
    if base.is_symlink() or not base.is_dir():
        return found
    for (
        dirpath,
        dirnames,
        filenames,
    ) in os.walk(base, followlinks=False, onerror=lambda _e: None):
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not (here / d).is_symlink()]
        found.extend(here / f for f in filenames if f.endswith(".lock"))
    return found


def git_lock_candidates(
    git_dir: Path,
    common_dir: Path | None = None,
    *,
    include_sibling_worktrees: bool = True,
) -> list[Path]:
    roots = [git_dir] if common_dir is None or common_dir == git_dir else [git_dir, common_dir]
    subdirs: tuple[str, ...] = ("refs", "logs", "modules")
    if include_sibling_worktrees:
        subdirs = (*subdirs, "worktrees")
    found: list[Path] = []
    for root in roots:
        if root.is_symlink() or not root.is_dir():
            continue
        found.extend(
            root / name for name in sorted(_KNOWN_GIT_LOCK_NAMES) if (root / name).exists()
        )
        for sub in subdirs:
            found.extend(_walk_locks(root / sub))
    seen: set[Path] = set()
    candidates: list[Path] = []
    for path in found:
        if path not in seen and _lock_path_is_reapable(path):
            seen.add(path)
            candidates.append(path)
    return candidates


def git_dirs_from_git_dir(git_dir: Path) -> tuple[Path, Path | None] | None:
    if not (git_dir / "HEAD").is_file():
        return None
    commondir = git_dir / "commondir"
    common: Path | None = None
    if commondir.is_file():
        with suppress(OSError):
            common = (git_dir / commondir.read_text(encoding="utf-8").strip()).resolve()
    return git_dir, common


def find_git_dirs(cwd: Path) -> tuple[Path, Path | None] | None:
    for directory in (cwd, *cwd.parents):
        dot_git = directory / ".git"
        if dot_git.is_dir():
            return dot_git, None
        if dot_git.is_file():
            try:
                text = dot_git.read_text(encoding="utf-8").strip()
            except OSError:
                return None
            if not text.startswith("gitdir:"):
                return None
            private = Path(text.split(":", 1)[1].strip())
            if not private.is_absolute():
                private = (directory / private).resolve()
            commondir = private / "commondir"
            common: Path | None = None
            if commondir.is_file():
                with suppress(OSError):
                    common = (private / commondir.read_text(encoding="utf-8").strip()).resolve()
            return private, common
    return None


_LOCK_FAILURE_MARKERS = (
    ".lock': file exists",
    "cannot lock ref",
    "could not lock config file",
    "unable to write index",
    "could not write index",
    "unable to lock",
    "could not lock",
)


def is_lock_failure(stderr: str) -> bool:
    lowered = stderr.lower()
    return any(marker in lowered for marker in _LOCK_FAILURE_MARKERS)
