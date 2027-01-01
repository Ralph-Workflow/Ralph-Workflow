from __future__ import annotations

import shlex
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from loguru import logger

from ralph.git._held_back_state import worktree_git_dir
from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.hardening import COMMIT_PIN_CONFIG_ARGS
from ralph.git.ignored_local_files import save_ignored_files
from ralph.git.merge import (
    WORKTREE_FOUND,
    WORKTREE_QUERY_FAILED,
    worktree_lookup,
)
from ralph.git.merge_obstructions import PATHS_PER_CALL, listed_paths
from ralph.git.operations import find_main_worktree_root
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_bytes_if_changed
from ralph.pipeline.open_operation import held_by_an_operation

_RECLAIM_REF_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
_RECLAIM_REF_MAX_COUNT = 20
_said: deque[tuple[Path, str]] = deque(maxlen=64)

if TYPE_CHECKING:
    from pathlib import Path


def target_worktree_lookup(repo_root: Path, target: str) -> tuple[str, Path | None]:
    try:
        return worktree_lookup(find_main_worktree_root(repo_root), target)
    except GIT_FAILURES:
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
    if held_by_an_operation(worktree):
        return None
    status = run_git(
        ("status", "--porcelain", "-z"), cwd=worktree, label="auto-integrate:reclaim-status"
    )
    if status.returncode != 0 or not status.stdout:
        return None
    snapshot = _create_snapshot(worktree, target)
    if snapshot is None or not _clear_saved_state(worktree, snapshot):
        return None
    discarded = len(status.stdout.rstrip("\0").split("\0"))
    logger.warning(
        "auto_integrate: reclaimed dirty target worktree {} into {}; discarded {} path(s). "
        "Bring your changes back on top of today's files with: {}",
        worktree,
        snapshot.ref,
        discarded,
        shlex.join(("git", "-C", str(worktree), "cherry-pick", "--no-commit", snapshot.ref)),
    )
    _prune_reclaim_refs(worktree, target, snapshot.ref)
    return ReclaimResult(str(worktree), snapshot.ref, discarded)


def _create_snapshot(worktree: Path, target: str) -> _Snapshot | None:
    index = _save_index(worktree)
    if index is None or held_by_an_operation(worktree):
        return None
    try:
        ref = _commit_everything(worktree, target)
    except GIT_FAILURES as exc:
        logger.warning("auto_integrate: {} is not cleaned up: {}", worktree, exc)
        ref = ""
    if not ref:
        _restore_index(worktree, index)
        return None
    return _Snapshot(ref, index)


def _commit_everything(worktree: Path, target: str) -> str:
    if run_git(("add", "-A"), cwd=worktree, label="auto-integrate:reclaim-stage").returncode != 0:
        return ""
    tree = run_git(("write-tree",), cwd=worktree, label="auto-integrate:reclaim-write-tree")
    if tree.returncode != 0 or not (tree_sha := tree.stdout.strip()):
        return ""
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
        return ""
    snapshot_ref = (
        f"refs/ralph-reclaim/{target}/"
        f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{snapshot_sha[:8]}"
    )
    result = run_git(
        ("update-ref", snapshot_ref, snapshot_sha), cwd=worktree, label="auto-integrate:reclaim-ref"
    )
    return snapshot_ref if result.returncode == 0 else ""


def _prune_reclaim_refs(worktree: Path, target: str, snapshot_ref: str) -> None:
    prefix = f"refs/ralph-reclaim/{target}/"
    try:
        listed = run_git(
            ("for-each-ref", "--format=%(refname) %(creatordate:unix)", prefix),
            cwd=worktree,
            label="auto-integrate:reclaim-list-refs",
        )
    except GIT_FAILURES as exc:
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
        _delete_reclaim_ref(worktree, ref)


def _delete_reclaim_ref(worktree: Path, ref: str) -> None:
    try:
        deleted = run_git(
            ("update-ref", "-d", ref), cwd=worktree, label="auto-integrate:reclaim-delete-ref"
        )
    except GIT_FAILURES as exc:
        logger.warning("auto_integrate: reclaim-ref deletion failed for {}: {}", ref, exc)
        return
    if deleted.returncode != 0:
        logger.warning(
            "auto_integrate: reclaim-ref deletion failed for {} (rc={})", ref, deleted.returncode
        )


def _reclaim_ref_timestamp(ref: tuple[str, int]) -> int:
    return ref[1]


def _clear_saved_state(worktree: Path, snapshot: _Snapshot) -> bool:
    if held_by_an_operation(worktree):
        logger.warning(
            "auto_integrate: a git operation was started in {} while its uncommitted work was being "
            "saved. Nothing in it was cleared, but all of its changes are staged now; they are also "
            "saved in {}",
            worktree,
            snapshot.ref,
        )
        return False
    if save_ignored_files(worktree, "HEAD"):
        _forget_snapshot(worktree, snapshot)
        return False
    refused = _clear(worktree, snapshot.ref, only_try=True)
    if refused:
        _say_once(worktree, refused)
        _forget_snapshot(worktree, snapshot)
        return False
    failed = _clear(worktree, snapshot.ref, only_try=False)
    if not failed:
        _stop_saying(worktree)
        return True
    logger.warning(
        "auto_integrate: {} is not cleared, because git could not finish; the next landing tries "
        "again. Its uncommitted work is saved in {}: {}",
        worktree,
        snapshot.ref,
        failed,
    )
    _put_back_what_was_cleared(worktree, snapshot.ref)
    _restore_index(worktree, snapshot.index)
    return False


def _clear(worktree: Path, ref: str, *, only_try: bool) -> str:
    try:
        if only_try:
            cleared = run_git(
                ("read-tree", "-n", "-m", "-u", ref, "HEAD"),
                cwd=worktree,
                label="auto-integrate:reclaim-try",
            )
        else:
            cleared = run_git(
                ("read-tree", "-m", "-u", ref, "HEAD"),
                cwd=worktree,
                label="auto-integrate:reclaim-clean",
            )
    except GIT_FAILURES as exc:
        return str(exc) or type(exc).__name__
    if cleared.returncode == 0:
        return ""
    return " ".join(cleared.stderr.split()) or f"git exited with {cleared.returncode}"


def _forget_snapshot(worktree: Path, snapshot: _Snapshot) -> None:
    if _restore_index(worktree, snapshot.index):
        _delete_reclaim_ref(worktree, snapshot.ref)


def _say_once(worktree: Path, reason: str) -> None:
    if (worktree, reason) in tuple(_said):
        return
    _said.append((worktree, reason))
    logger.warning(
        "auto_integrate: {} is not cleared, because it changed while its uncommitted work was being "
        "saved. Nothing in it was touched, and the next landing tries again: {}",
        worktree,
        reason,
    )


def _stop_saying(worktree: Path) -> None:
    for entry in tuple(_said):
        if entry[0] == worktree:
            with suppress(ValueError):
                _said.remove(entry)


def _put_back_what_was_cleared(worktree: Path, ref: str) -> None:
    source = f"--source={ref}"
    try:
        cleared = _cleared_paths(worktree, ref)
        for start in range(0, len(cleared), PATHS_PER_CALL):
            batch = cleared[start : start + PATHS_PER_CALL]
            restored = run_git(
                ("--literal-pathspecs", "restore", source, "--worktree", "--", *batch),
                cwd=worktree,
                label="auto-integrate:reclaim-restore-tree",
            )
            if restored.returncode != 0:
                raise RuntimeError(" ".join(restored.stderr.split()))
    except GIT_FAILURES as exc:
        logger.error(
            "auto_integrate: uncommitted changes of {} may be missing from it, because putting "
            "them back failed ({}). All of them are saved in {}. To take back one file as it was "
            "then, add its path to: {}",
            worktree,
            exc,
            ref,
            shlex.join(("git", "-C", str(worktree), "restore", source, "--worktree", "--")),
        )


def _cleared_paths(worktree: Path, ref: str) -> list[str]:
    compared = run_git(
        ("read-tree", "HEAD"), cwd=worktree, label="auto-integrate:reclaim-compare-with-head"
    )
    if compared.returncode != 0:
        raise RuntimeError(" ".join(compared.stderr.split()))
    names = ("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z")
    saved = listed_paths(worktree, "saved", *names, "HEAD", ref, "--")
    added = listed_paths(worktree, "added", *names, "--diff-filter=A", "HEAD", ref, "--")
    edited = listed_paths(worktree, "edited", *names, "--diff-filter=d", "HEAD", "--")
    there = {path for path in added if _is_there(worktree / path)}
    return [path for path in saved if path not in there.union(edited)]


def _is_there(place: Path) -> bool:
    try:
        place.lstat()
    except OSError:
        return False
    return True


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


def _restore_index(worktree: Path, index: _SavedIndex) -> bool:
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
        return False
    return True


__all__ = ["ReclaimResult", "reclaim_dirty_target_worktree", "target_worktree_lookup"]
