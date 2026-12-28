from __future__ import annotations

import re
import tempfile
from difflib import SequenceMatcher
from functools import partial
from itertools import chain, combinations
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ralph.git.commit_hook_rejected_error import CommitHookRejectedError
from ralph.git.commit_tree_mismatch_error import CommitTreeMismatchError
from ralph.git.git_operation_error import GitOperationError
from ralph.git.subprocess_runner import GitRunOptions, run_git

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_SIZE_REJECTION = re.compile(
    r"^Commit too big: \d+ files, \d+ changed text lines "
    r"\(limits: ([1-9]\d{0,8}) files, ([1-9]\d{0,8}) lines\)\.?$",
    re.MULTILINE,
)
_MAX_BATCHES = 256
_MAX_SPLIT_ATTEMPTS = 3
_MAX_REPACK_ATTEMPTS = 32
_MIN_OMISSION_BUNDLES = 4


def _git(root: Path, *args: str, input_data: str | None = None) -> str:
    result = run_git(
        args,
        cwd=root,
        label="git-split-commit",
        options=GitRunOptions(input_data=input_data, text=False),
    )
    if result.returncode:
        raise GitOperationError("split_commit", result.stderr.strip() or result.stdout.strip())
    return result.stdout


def _changed_paths(root: Path, base: str, approved: str) -> Iterator[tuple[str, int]]:
    stats = _git(root, "diff", "--numstat", "-z", "--no-renames", base, approved)
    for record in stats.rstrip("\0").split("\0"):
        if record:
            added, deleted, path = record.split("\t", 2)
            yield path, 0 if added == "-" else int(added) + int(deleted)


def _batches(
    root: Path, base: str, approved: str, file_limit: int, line_limit: int
) -> Iterator[tuple[str, ...]]:
    batch: list[str] = []
    files = 0
    lines = 0
    paths = dict(_changed_paths(root, base, approved))
    for asset in tuple(paths):
        if asset not in paths:
            continue
        changed_lines = paths.pop(asset)
        bundle = [asset]
        for suffix in (".import", ".uid"):
            sidecar = asset + suffix
            if sidecar in paths:
                changed_lines += paths.pop(sidecar)
                bundle.append(sidecar)
        if batch and (files >= file_limit or lines + changed_lines > line_limit):
            yield tuple(batch)
            batch.clear()
            files = 0
            lines = 0
        if changed_lines > line_limit:
            yield tuple(bundle)
        else:
            batch.extend(bundle)
            files += 1
            lines += changed_lines
    if batch:
        yield tuple(batch)


def _entry(root: Path, tree: str, path: str) -> tuple[str, str]:
    record = _git(root, "--literal-pathspecs", "ls-tree", "-z", tree, "--", path)
    if not record:
        return "100644", ""
    metadata, _ = record.split("\t", 1)
    mode, kind, oid = metadata.split()
    if kind != "blob" or mode not in {"100644", "100755"}:
        raise GitOperationError("split_commit", f"cannot split non-regular file {path!r}")
    return mode, oid


def _intermediate_blobs(before: str, after: str, limit: int) -> Iterator[str]:
    old = _git_lines(before)
    new = _git_lines(after)
    current = old.copy()
    shift = 0
    budget = limit
    for op, start, stop, new_start, new_stop in SequenceMatcher(None, old, new).get_opcodes():
        if op == "equal":
            continue
        offset = start + shift
        remaining = stop - start
        while remaining:
            size = min(remaining, budget)
            del current[offset : offset + size]
            remaining -= size
            budget -= size
            if not budget:
                yield "".join(current)
                budget = limit
        cursor = new_start
        while cursor < new_stop:
            chunk = new[cursor : min(cursor + budget, new_stop)]
            current[offset:offset] = chunk
            offset += len(chunk)
            cursor += len(chunk)
            budget -= len(chunk)
            if not budget:
                yield "".join(current)
                budget = limit
        shift = offset - stop


def _git_lines(content: str) -> list[str]:
    *complete, tail = content.split("\n")
    lines = [line + "\n" for line in complete]
    if tail:
        lines.append(tail)
    return lines


def _restore_index(root: Path, tree: str, paths: tuple[str, ...]) -> None:
    _git(root, "--literal-pathspecs", "restore", "--staged", f"--source={tree}", "--", *paths)


def _candidate_trees(
    root: Path, parent: str, approved: str, paths: tuple[str, ...], line_limit: int
) -> Iterator[str]:
    _restore_index(root, approved, paths)
    tree = _git(root, "write-tree").strip()
    if len(paths) == 1 and sum(n for _, n in _changed_paths(root, parent, tree)) > line_limit:
        path = paths[0]
        old_mode, old_oid = _entry(root, parent, path)
        mode, new_oid = _entry(root, approved, path)
        before = _git(root, "cat-file", "blob", old_oid) if old_oid else ""
        after = _git(root, "cat-file", "blob", new_oid) if new_oid else ""
        for content in _intermediate_blobs(before, after, line_limit):
            if content == after:
                break
            oid = _git(root, "hash-object", "-w", "--stdin", input_data=content).strip()
            _git(
                root,
                "update-index",
                "--add",
                "--cacheinfo",
                mode if new_oid else old_mode,
                oid,
                path,
            )
            yield _git(root, "write-tree").strip()
        _restore_index(root, approved, paths)
    yield _git(root, "write-tree").strip()


def _commit_batches(
    root: Path,
    base: str,
    approved: str,
    limits: tuple[int, int],
    hook_limits: tuple[int, int],
    commit: Callable[[Path, int], None],
) -> str:
    file_limit, line_limit = limits
    parent = base
    count = 0
    pending = list(_batches(root, base, approved, file_limit, line_limit))
    while pending:
        previous_count = count
        deferred: list[tuple[str, ...]] = []
        blocked: CommitHookRejectedError | None = None
        for paths in pending:
            for tree in _candidate_trees(root, parent, approved, paths, line_limit):
                if _git(root, "rev-parse", "HEAD^{tree}").strip() == tree:
                    continue
                if count >= _MAX_BATCHES:
                    raise GitOperationError("split_commit", "too many batches")
                _git(root, "read-tree", parent)
                _git(root, "read-tree", "--reset", "-u", tree)
                try:
                    commit(root, count + 1)
                except CommitHookRejectedError as exc:
                    if _SIZE_REJECTION.search(exc.hook_output):
                        raise
                    if _git(root, "rev-parse", "HEAD").strip() != parent:
                        raise CommitTreeMismatchError("a rejected hook advanced HEAD") from exc
                    _git(root, "read-tree", "--reset", "-u", parent)
                    deferred.append(paths)
                    blocked = exc
                    logger.info(
                        "Deferring rejected split batch until other changes land: {}", paths
                    )
                    break
                count += 1
                parent = _validated_parent(root, tree, parent)
        if blocked is not None and count == previous_count:
            if count >= _MAX_BATCHES:
                raise GitOperationError("split_commit", "too many batches")
            recovered = _repack_deferred(
                root,
                parent,
                approved,
                deferred,
                limits,
                hook_limits,
                partial(commit, root, count + 1),
            )
            if recovered is None:
                raise blocked
            tree, included = recovered
            count += 1
            parent = _validated_parent(root, tree, parent)
            deferred = [
                rest for batch in deferred if (rest := tuple(p for p in batch if p not in included))
            ]
        pending = deferred
    if _git(root, "rev-parse", "HEAD^{tree}").strip() != approved:
        raise CommitTreeMismatchError("split commits do not reproduce the approved tree")
    return parent


def _repack_deferred(
    root: Path,
    parent: str,
    approved: str,
    deferred: list[tuple[str, ...]],
    limits: tuple[int, int],
    hook_limits: tuple[int, int],
    commit: Callable[[], None],
) -> tuple[str, set[str]] | None:
    file_limit, line_limit = hook_limits
    remaining = dict(_changed_paths(root, parent, approved))
    paths = tuple(path for batch in deferred for path in batch if path in remaining)
    bundles = [
        tuple(p for p in (path, path + ".import", path + ".uid") if p in paths)
        for path in paths
        if not (path.endswith((".import", ".uid")) and path.rsplit(".", 1)[0] in paths)
    ]
    batch_bundles = [tuple(path for path in batch if path in remaining) for batch in deferred]
    sliced = (
        batch for batch in batch_bundles if len(batch) == 1 and remaining[batch[0]] > limits[1]
    )
    attempts = 0
    for group in chain(sliced, _repack_candidates(bundles, batch_bundles)):
        if len(group) > file_limit or sum(remaining[p] for p in group) > line_limit:
            continue
        if attempts >= _MAX_REPACK_ATTEMPTS:
            break
        attempts += 1
        _restore_index(root, approved, group)
        tree = _git(root, "write-tree").strip()
        _git(root, "read-tree", parent)
        _git(root, "read-tree", "--reset", "-u", tree)
        try:
            commit()
        except CommitHookRejectedError as exc:
            if _git(root, "rev-parse", "HEAD").strip() != parent:
                raise CommitTreeMismatchError("a rejected hook advanced HEAD") from exc
            _git(root, "read-tree", "--reset", "-u", parent)
        else:
            return tree, set(group)
    return None


def _repack_candidates(
    bundles: list[tuple[str, ...]], batches: list[tuple[str, ...]]
) -> Iterator[tuple[str, ...]]:
    original = set(batches)
    yield from (bundle for bundle in bundles if bundle not in original)
    yield tuple(path for bundle in bundles for path in bundle)
    if len(bundles) >= _MIN_OMISSION_BUNDLES:
        yield from (
            tuple(path for bundle in group for path in bundle)
            for group in combinations(bundles, len(bundles) - 1)
        )
    yield from (left + right for left, right in combinations(batches, 2) if left and right)
    yield from (
        left + right for left, right in combinations(bundles, 2) if left + right not in original
    )


def _validated_parent(root: Path, tree: str, parent: str) -> str:
    if _git(root, "rev-parse", "HEAD^{tree}").strip() != tree:
        raise CommitTreeMismatchError("a hook changed the contents of a split commit")
    if _git(root, "rev-parse", "HEAD^").strip() != parent:
        raise CommitTreeMismatchError("a hook changed the parent of a split commit")
    return _git(root, "rev-parse", "HEAD").strip()


def retry_size_rejection(
    root: Path,
    ref: str,
    base: str,
    approved: str,
    rejection: CommitHookRejectedError,
    commit: Callable[[Path, int], None],
) -> str:
    match = _SIZE_REJECTION.search(rejection.hook_output)
    if match is None or not base or _git(root, "write-tree").strip() != approved:
        raise rejection
    limits = int(match[1]), int(match[2])
    hook_limits = limits
    for attempt in range(_MAX_SPLIT_ATTEMPTS):
        try:
            return _split_approved_tree(root, ref, base, approved, limits, hook_limits, commit)
        except CommitHookRejectedError as exc:
            if not _SIZE_REJECTION.search(exc.hook_output) or attempt == _MAX_SPLIT_ATTEMPTS - 1:
                raise
            smaller = tuple(max(1, limit // 2) for limit in limits)
            if smaller == limits:
                raise
            limits = smaller[0], smaller[1]
            logger.info("Hook refused a split commit on size; retrying with limits {}", limits)
    raise rejection


def _split_approved_tree(
    root: Path,
    ref: str,
    base: str,
    approved: str,
    limits: tuple[int, int],
    hook_limits: tuple[int, int],
    commit: Callable[[Path, int], None],
) -> str:
    with tempfile.TemporaryDirectory(prefix="ralph-split-") as scratch:
        checkout = Path(scratch) / "checkout"
        _git(root, "worktree", "add", "--detach", "--no-checkout", str(checkout), base)
        try:
            _git(checkout, "read-tree", "--reset", "-u", base)
            sha = _commit_batches(checkout, base, approved, limits, hook_limits, commit)
            if _git(root, "write-tree").strip() != approved:
                raise CommitTreeMismatchError("the approved index changed while splitting commits")
            if _git(root, "symbolic-ref", "HEAD").strip() != ref:
                raise GitOperationError("split_commit", "the active branch changed")
            _git(root, "update-ref", ref, sha, base)
        finally:
            try:
                _git(root, "worktree", "remove", "--force", str(checkout))
            except GitOperationError as exc:
                logger.warning("Could not clean up split commit checkout {}: {}", checkout, exc)
    return sha


__all__ = ["retry_size_rejection"]
