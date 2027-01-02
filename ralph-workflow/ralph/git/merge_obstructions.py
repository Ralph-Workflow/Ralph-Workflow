from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ralph.git.subprocess_runner import GitRunOptions, run_git

if TYPE_CHECKING:
    from collections.abc import Sequence


def ancestry_state(repo_root: Path | str, ancestor: str, descendant: str) -> bool | None:
    if ancestor and ancestor == descendant:
        return True
    try:
        result = run_git(
            ("merge-base", "--is-ancestor", ancestor, descendant),
            cwd=Path(repo_root),
            label="git-is-ancestor",
        )
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as exc:
        logger.warning("ancestry query {} -> {} failed: {}", ancestor, descendant, exc)
        return None
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    return None


def _nul_fields(text: str) -> list[str]:
    return [field for field in text.split("\0") if field]


def listed_paths(root: Path, step: str, *args: str) -> list[str]:
    result = run_git(
        args, cwd=root, label=f"ignored-files:{step}", options=GitRunOptions(text=False)
    )
    if result.returncode != 0:
        raise RuntimeError("git did not say which local files are affected")
    if result.stdout and not result.stdout.endswith("\0"):
        raise RuntimeError("the answer of git about local files is not complete")
    return _nul_fields(result.stdout)


_LS_TREE_META_FIELDS = 3
PATHS_PER_CALL = 500


def _untracked_files_identical_to(root: Path, target: str) -> dict[str, str]:
    untracked = run_git(
        ("ls-files", "--others", "--exclude-standard", "-z"),
        cwd=root,
        label="git-untracked-obstructions",
    )
    candidates = _nul_fields(untracked.stdout) if untracked.returncode == 0 else []
    before = {
        path: digest
        for path in paths_identical_to(root, target, candidates)
        if (digest := _digest(root / path))
    }
    return {path: before[path] for path in paths_identical_to(root, target, list(before))}


def _digest(file: Path) -> str:
    if file.is_symlink() or not file.is_file():
        return ""
    try:
        with file.open("rb") as content:
            return hashlib.file_digest(content, "sha256").hexdigest()
    except OSError:
        return ""


def _removed_unless_changed(file: Path, before: str) -> bool:
    aside = file.with_name(f"{file.name}.ralph-{uuid.uuid4().hex}")
    file.rename(aside)
    if _digest(aside) == before:
        aside.unlink()
        return True
    try:
        file.hardlink_to(aside)
    except FileExistsError:
        logger.warning("{} changed twice meanwhile; the earlier version is in {}", file, aside)
        return False
    except OSError:
        aside.rename(file)
        return False
    aside.unlink()
    return False


def paths_identical_to(root: Path, target: str, candidates: Sequence[str]) -> list[str]:
    identical: list[str] = []
    for start in range(0, len(candidates), PATHS_PER_CALL):
        identical += _identical_in_one_call(
            root, target, candidates[start : start + PATHS_PER_CALL]
        )
    return identical


def _identical_in_one_call(root: Path, target: str, candidates: Sequence[str]) -> list[str]:
    tree = run_git(
        ("ls-tree", "-r", "-z", "--full-tree", target, "--", *candidates),
        cwd=root,
        label="git-target-blobs",
    )
    target_blobs: dict[str, str] = {}
    for entry in _nul_fields(tree.stdout) if tree.returncode == 0 else []:
        meta, _, path = entry.partition("\t")
        parts = meta.split()
        if len(parts) == _LS_TREE_META_FIELDS and parts[1] == "blob":
            target_blobs[path] = parts[2]
    if not target_blobs:
        return []
    paths = sorted(target_blobs)
    hashed = run_git(("hash-object", "--", *paths), cwd=root, label="git-hash-obstructions")
    oids = hashed.stdout.split() if hashed.returncode == 0 else []
    if len(oids) != len(paths):
        return []
    return [path for path, oid in zip(paths, oids, strict=True) if oid == target_blobs[path]]


def clear_untracked_merge_obstructions(repo_root: Path | str, target: str) -> tuple[str, ...]:
    root = Path(repo_root)
    identical = _untracked_files_identical_to(root, target)
    removed: list[str] = []
    for path, before in identical.items():
        try:
            if _removed_unless_changed(root / path, before):
                removed.append(path)
        except OSError as exc:
            logger.warning("could not remove merge obstruction {}: {}", path, exc)
    if removed:
        logger.warning(
            "removed {} untracked file(s) identical to '{}' that would block the merge: {}",
            len(removed),
            target,
            ", ".join(removed),
        )
    return tuple(removed)


_REFUSAL_PATHS_SHOWN = 10

_OVERWRITE_REFUSALS: tuple[tuple[str, str], ...] = (
    ("untracked working tree files would be overwritten", "untracked files would be overwritten"),
    (
        "local changes to the following files would be overwritten",
        "local changes would be overwritten",
    ),
)


def merge_refusal(output: str) -> tuple[str, tuple[str, ...]] | None:
    lowered = output.lower()
    for needle, label in _OVERWRITE_REFUSALS:
        if needle not in lowered:
            continue
        paths = tuple(
            line.strip()
            for line in output.splitlines()
            if line.startswith(("\t", "    ")) and line.strip()
        )
        shown = ", ".join(paths[:_REFUSAL_PATHS_SHOWN])
        if len(paths) > _REFUSAL_PATHS_SHOWN:
            shown += f" (+{len(paths) - _REFUSAL_PATHS_SHOWN} more)"
        reason = f"merge refused: {label}: {shown}" if shown else f"merge refused: {label}"
        return reason, paths
    return None


__all__ = [
    "PATHS_PER_CALL",
    "ancestry_state",
    "clear_untracked_merge_obstructions",
    "listed_paths",
    "merge_refusal",
    "paths_identical_to",
]
