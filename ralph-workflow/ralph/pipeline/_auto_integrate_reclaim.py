from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from git.exc import GitError
from loguru import logger

from ralph.git._held_back_state import worktree_git_dir
from ralph.git.hardening import COMMIT_PIN_CONFIG_ARGS
from ralph.git.merge import (
    WORKTREE_FOUND,
    WORKTREE_QUERY_FAILED,
    merge_in_progress,
    worktree_lookup,
)
from ralph.git.operations import find_main_worktree_root
from ralph.git.rebase.rebase import rebase_in_progress
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_bytes_if_changed

_RECLAIM_REF_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
_RECLAIM_REF_MAX_COUNT = 20

if TYPE_CHECKING:
    from pathlib import Path


def target_worktree_lookup(repo_root: Path, target: str) -> tuple[str, Path | None]:
    try:
        return worktree_lookup(find_main_worktree_root(repo_root), target)
    except (GitError, OSError, RuntimeError, ValueError, KeyError):
        return WORKTREE_QUERY_FAILED, None


@dataclass(frozen=True)
class ReclaimResult:
    worktree_path: str
    snapshot_ref: str
    discarded_path_count: int


@dataclass(frozen=True)
class _SavedIndex:
    path: Path
    content: bytes


@dataclass(frozen=True)
class _Snapshot:
    ref: str
    index: _SavedIndex


def reclaim_dirty_target_worktree(worktree: Path, target: str) -> ReclaimResult | None:
    verdict, owner = target_worktree_lookup(worktree, target)
    if verdict != WORKTREE_FOUND or owner is None or owner.resolve() != worktree.resolve():
        return None
    if merge_in_progress(worktree) or rebase_in_progress(worktree):
        return None
    status = run_git(
        ("status", "--porcelain", "-z"), cwd=worktree, label="auto-integrate:reclaim-status"
    )
    if status.returncode != 0 or not status.stdout:
        return None
    snapshot = _create_snapshot(worktree, target)
    if snapshot is None:
        return None
    if not _discard_dirty_state(worktree):
        _restore_discarded_state(worktree, snapshot)
        return None
    discarded = len(status.stdout.rstrip("\0").split("\0"))
    logger.warning(
        "auto_integrate: reclaimed dirty target worktree {} into {}; discarded {} path(s). "
        "Recover with: git -C {} restore --source={} --staged --worktree .",
        worktree,
        snapshot.ref,
        discarded,
        worktree,
        snapshot.ref,
    )
    return ReclaimResult(str(worktree), snapshot.ref, discarded)


def _create_snapshot(worktree: Path, target: str) -> _Snapshot | None:
    index = _save_index(worktree)
    if index is None:
        return None
    if run_git(("add", "-A"), cwd=worktree, label="auto-integrate:reclaim-stage").returncode != 0:
        _restore_index(worktree, index)
        return None
    tree = run_git(("write-tree",), cwd=worktree, label="auto-integrate:reclaim-write-tree")
    if tree.returncode != 0 or not (tree_sha := tree.stdout.strip()):
        _restore_index(worktree, index)
        return None
    commit = run_git(
        (
            *COMMIT_PIN_CONFIG_ARGS,
            "commit-tree",
            tree_sha,
            "-p",
            "HEAD",
            "-m",
            "ralph reclaim snapshot",
        ),
        cwd=worktree,
        label="auto-integrate:reclaim-commit",
    )
    if commit.returncode != 0 or not (snapshot_sha := commit.stdout.strip()):
        _restore_index(worktree, index)
        return None
    snapshot_ref = (
        f"refs/ralph-reclaim/{target}/"
        f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{snapshot_sha[:8]}"
    )
    result = run_git(
        ("update-ref", snapshot_ref, snapshot_sha), cwd=worktree, label="auto-integrate:reclaim-ref"
    )
    if result.returncode != 0:
        _restore_index(worktree, index)
        return None
    _prune_reclaim_refs(worktree, target, snapshot_ref)
    return _Snapshot(snapshot_ref, index)


def _prune_reclaim_refs(worktree: Path, target: str, snapshot_ref: str) -> None:
    prefix = f"refs/ralph-reclaim/{target}/"
    try:
        listed = run_git(
            ("for-each-ref", "--format=%(refname) %(creatordate:unix)", prefix),
            cwd=worktree,
            label="auto-integrate:reclaim-list-refs",
        )
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("auto_integrate: reclaim-ref listing failed: {}", exc)
        return
    if listed.returncode != 0:
        logger.warning("auto_integrate: reclaim-ref listing failed (rc={})", listed.returncode)
        return
    refs: list[tuple[str, int]] = []
    for line in listed.stdout.splitlines():
        ref, separator, timestamp_text = line.rpartition(" ")
        if not separator or not ref.startswith(prefix):
            continue
        try:
            refs.append((ref, int(timestamp_text)))
        except ValueError:
            logger.warning("auto_integrate: reclaim-ref has invalid timestamp: {}", ref)
    cutoff = int(datetime.now(UTC).timestamp()) - _RECLAIM_REF_MAX_AGE_SECONDS
    retained = {snapshot_ref}
    refs.sort(key=_reclaim_ref_timestamp, reverse=True)
    for ref, ref_timestamp in refs:
        if (
            ref != snapshot_ref
            and ref_timestamp >= cutoff
            and len(retained) < _RECLAIM_REF_MAX_COUNT
        ):
            retained.add(ref)
    for ref, _timestamp in refs:
        if ref in retained:
            continue
        try:
            deleted = run_git(
                ("update-ref", "-d", ref),
                cwd=worktree,
                label="auto-integrate:reclaim-delete-ref",
            )
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            logger.warning("auto_integrate: reclaim-ref deletion failed for {}: {}", ref, exc)
            continue
        if deleted.returncode != 0:
            logger.warning(
                "auto_integrate: reclaim-ref deletion failed for {} (rc={})",
                ref,
                deleted.returncode,
            )


def _reclaim_ref_timestamp(ref: tuple[str, int]) -> int:
    return ref[1]


def _restore_discarded_state(worktree: Path, snapshot: _Snapshot) -> None:
    source = f"--source={snapshot.ref}"
    restored = run_git(
        ("restore", source, "--worktree", "."),
        cwd=worktree,
        label="auto-integrate:reclaim-restore-tree",
    )
    if restored.returncode != 0:
        logger.error(
            "auto_integrate: uncommitted changes of {} may be missing from it, because putting "
            "them back failed ({}). All of them are saved in {}. Recover with: git -C {} restore "
            "{} --worktree .",
            worktree,
            restored.stderr.strip(),
            snapshot.ref,
            worktree,
            source,
        )
    _restore_index(worktree, snapshot.index)


def _save_index(worktree: Path) -> _SavedIndex | None:
    git_dir = worktree_git_dir(worktree)
    if git_dir is None:
        return None
    path = git_dir / "index"
    try:
        return _SavedIndex(path, DEFAULT_FILE_BACKEND.read_bytes(path))
    except OSError as exc:
        logger.warning(
            "auto_integrate: {} is not cleaned up, because its index could not be saved ({})",
            worktree,
            exc,
        )
        return None


def _restore_index(worktree: Path, index: _SavedIndex) -> None:
    try:
        atomic_write_bytes_if_changed(
            DEFAULT_FILE_BACKEND,
            index.path,
            index.content,
            tmp_path=index.path.with_name("index.ralph-restore"),
        )
    except OSError as exc:
        logger.error(
            "auto_integrate: could not restore what was staged in {} ({}). The files themselves "
            "are not affected",
            worktree,
            exc,
        )


def _discard_dirty_state(worktree: Path) -> bool:
    reset = run_git(("reset", "--hard", "HEAD"), cwd=worktree, label="auto-integrate:reclaim-reset")
    if reset.returncode != 0:
        return False
    clean = run_git(("clean", "-fd"), cwd=worktree, label="auto-integrate:reclaim-clean")
    return clean.returncode == 0


__all__ = ["ReclaimResult", "reclaim_dirty_target_worktree", "target_worktree_lookup"]
