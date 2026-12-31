from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.hardening import COMMIT_PIN_CONFIG_ARGS
from ralph.git.subprocess_runner import GitRunOptions, run_git

if TYPE_CHECKING:
    from collections.abc import Callable

_LS_TREE_META_FIELDS = 3
_REFS_SPLIT_PARTS: Final[int] = 2


def qualified_backup_ref(owning_worktree: str | None, pre_feature_sha: str) -> str:
    wt8 = hashlib.sha256(str(owning_worktree).encode("utf-8")).hexdigest()[:8]
    return f"refs/rebase-backup/{wt8}-{pre_feature_sha[:8]}-{pre_feature_sha}"


def create_rebase_backup_ref(
    root: Path, pre_feature_sha: str | None, owning_worktree: str | None = None
) -> str | None:
    if pre_feature_sha is None:
        return None
    backup_name = qualified_backup_ref(
        owning_worktree if owning_worktree is not None else str(root), pre_feature_sha
    )
    try:
        from ralph.pipeline._auto_integrate_recovery_git_state import (
            common_git_dir,
            rebase_bookkeeping_dir,
        )

        common = common_git_dir(root) or rebase_bookkeeping_dir(root)
        if common is not None:
            ref_file = common / backup_name
            ref_file.parent.mkdir(parents=True, exist_ok=True)
            ref_file.write_text(f"{pre_feature_sha}\n", encoding="utf-8")
            return backup_name
    except OSError:
        pass
    try:
        result = run_git(
            ("update-ref", backup_name, pre_feature_sha),
            cwd=root,
            label="auto-integrate:backup-ref-create",
        )
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        raise RuntimeError(
            "auto_integrate: B11/E5 backup-ref creation raised unexpectedly; "
            f"refusing to start without recovery reachability: {exc}"
        ) from exc
    if result.returncode != 0:
        stderr = (result.stderr or result.stdout).strip()[:200]
        raise RuntimeError(
            "auto_integrate: B11/E5 backup-ref creation failed "
            f"(rc={result.returncode}): {stderr}; refusing to start"
        )
    return backup_name


def create_stale_resolution_snapshot(
    root: Path,
    feature_name: str | None,
    head_sha: str,
    owning_worktree: str | None = None,
) -> tuple[str, str]:
    if not head_sha:
        raise RuntimeError("auto_integrate: stale-resolution snapshot requires HEAD")

    head_tree = _snapshot_head_tree(root, head_sha)
    staged_entries = _snapshot_tree_entries(
        root,
        _snapshot_tree(root, label="auto-integrate:stale-snapshot-index"),
    )
    worktree_entries = _snapshot_worktree_entries(root, head_tree)
    untracked_entries = _snapshot_untracked_entries(root)
    snapshot_staged_tree = _snapshot_build_tree(
        root,
        [*staged_entries, *untracked_entries],
    )
    snapshot_worktree_tree = _snapshot_build_tree(
        root,
        [*worktree_entries, *untracked_entries],
    )

    if snapshot_staged_tree == snapshot_worktree_tree:
        if snapshot_staged_tree == head_tree:
            feature_sha = head_sha
            snapshot_sha = head_sha
        else:
            feature_sha = _snapshot_commit(root, snapshot_staged_tree, (head_sha,))
            snapshot_sha = feature_sha
    else:
        worktree_commit = _snapshot_commit(root, snapshot_worktree_tree, (head_sha,))
        feature_sha = worktree_commit
        snapshot_sha = _snapshot_commit(
            root,
            snapshot_staged_tree,
            (head_sha, worktree_commit),
        )

    backup_ref = _stale_resolution_ref_name(
        feature_name=feature_name,
        head_sha=head_sha,
        staged_tree=snapshot_staged_tree,
        worktree_tree=snapshot_worktree_tree,
        owning_worktree=owning_worktree or str(root),
    )
    try:
        from ralph.pipeline._auto_integrate_recovery_git_state import (
            common_git_dir,
            rebase_bookkeeping_dir,
        )

        common = common_git_dir(root) or rebase_bookkeeping_dir(root)
        if common is not None:
            ref_file = common / backup_ref
            ref_file.parent.mkdir(parents=True, exist_ok=True)
            ref_file.write_text(f"{snapshot_sha}\n", encoding="utf-8")
            return backup_ref, feature_sha
    except OSError:
        pass
    created = run_git(
        ("update-ref", backup_ref, snapshot_sha),
        cwd=root,
        label="auto-integrate:stale-snapshot-ref-create",
    )
    if created.returncode != 0:
        stderr = (created.stderr or created.stdout).strip()[:200]
        raise RuntimeError(
            "auto_integrate: stale-resolution backup-ref creation failed "
            f"(rc={created.returncode}): {stderr}; refusing to clear stale intent"
        )
    return backup_ref, feature_sha


def _snapshot_tree(root: Path, *, label: str) -> str:
    result = run_git(("write-tree",), cwd=root, label=label)
    tree = result.stdout.strip()
    if result.returncode != 0 or not tree:
        stderr = (result.stderr or result.stdout).strip()[:200]
        raise RuntimeError(f"auto_integrate: snapshot tree is unreadable: {stderr}")
    return tree


def _snapshot_head_tree(root: Path, head_sha: str) -> str:
    result = run_git(
        ("rev-parse", "--verify", f"{head_sha}^{{tree}}"),
        cwd=root,
        label="auto-integrate:stale-snapshot-head-tree",
    )
    tree = result.stdout.strip()
    if result.returncode != 0 or not tree:
        stderr = (result.stderr or result.stdout).strip()[:200]
        raise RuntimeError(f"auto_integrate: snapshot HEAD tree is unreadable: {stderr}")
    return tree


def _snapshot_untracked_paths(root: Path) -> tuple[str, ...]:
    result = run_git(
        ("ls-files", "--others", "--exclude-standard", "-z"),
        cwd=root,
        label="auto-integrate:stale-snapshot-untracked",
    )
    if result.returncode != 0:
        stderr = (result.stderr or result.stdout).strip()[:200]
        raise RuntimeError(f"auto_integrate: snapshot untracked paths are unreadable: {stderr}")
    return tuple(
        path for path in result.stdout.split("\0") if path and not path.startswith(".agent/")
    )


def _snapshot_tree_entries(root: Path, tree: str) -> list[tuple[str, str, str, str]]:
    result = run_git(
        ("ls-tree", "-r", "-z", tree),
        cwd=root,
        label="auto-integrate:stale-snapshot-ls-tree",
    )
    if result.returncode != 0:
        stderr = (result.stderr or result.stdout).strip()[:200]
        raise RuntimeError(f"auto_integrate: snapshot tree rows are unreadable: {stderr}")
    entries: list[tuple[str, str, str, str]] = []
    for row in result.stdout.split("\0"):
        if not row:
            continue
        meta, _, path = row.partition("\t")
        fields = meta.split()
        if len(fields) != _LS_TREE_META_FIELDS:
            continue
        mode, kind, oid = fields
        entries.append((path, mode, kind, oid))
    return entries


def _snapshot_worktree_entries(
    root: Path,
    head_tree: str,
) -> list[tuple[str, str, str, str]]:
    created = run_git(
        ("stash", "create", "ralph stale-resolution work snapshot"),
        cwd=root,
        label="auto-integrate:stale-snapshot-stash-create",
    )
    if created.returncode != 0:
        stderr = (created.stderr or created.stdout).strip()[:200]
        raise RuntimeError(f"auto_integrate: snapshot worktree state is unreadable: {stderr}")
    stash_sha = created.stdout.strip()
    if not stash_sha:
        return _snapshot_tree_entries(root, head_tree)
    tree = _snapshot_head_tree(root, stash_sha)
    return _snapshot_tree_entries(root, tree)


def _snapshot_untracked_entries(root: Path) -> list[tuple[str, str, str, str]]:
    entries: list[tuple[str, str, str, str]] = []
    for path in _snapshot_untracked_paths(root):
        if path.endswith("/"):
            gitlink = _snapshot_nested_repo_gitlink(root, path.rstrip("/"))
            if gitlink is not None:
                entries.append(gitlink)
            continue
        entries.append((path, *_snapshot_untracked_blob(root, path)))
    return entries


def _snapshot_nested_repo_gitlink(root: Path, path: str) -> tuple[str, str, str, str] | None:
    nested_root = root / path
    result = run_git(
        ("rev-parse", "--show-toplevel", "HEAD^{commit}"),
        cwd=nested_root,
        label="auto-integrate:stale-snapshot-nested-head",
    )
    lines = result.stdout.split("\n")
    toplevel = lines[0].strip() if lines else ""
    nested_head = lines[1].strip() if len(lines) > 1 else ""
    if (
        result.returncode != 0
        or not nested_head
        or not toplevel
        or Path(toplevel).resolve() != nested_root.resolve()
    ):
        logger.warning(
            "auto_integrate: snapshot skips untracked nested repository {} (no commit to record)",
            path,
        )
        return None
    return (path, "160000", "commit", nested_head)


def _snapshot_untracked_blob(root: Path, path: str) -> tuple[str, str, str]:
    absolute = root / path
    if absolute.is_symlink():
        target = os.fsencode(absolute.readlink())
        result = run_git(
            ("hash-object", "-w", "--stdin"),
            cwd=root,
            label="auto-integrate:stale-snapshot-hash-symlink",
            options=GitRunOptions(input_data=target),
        )
        oid = result.stdout.strip()
        if result.returncode != 0 or not oid:
            stderr = (result.stderr or result.stdout).strip()[:200]
            raise RuntimeError(f"auto_integrate: snapshot could not hash {path}: {stderr}")
        return ("120000", "blob", oid)
    result = run_git(
        ("hash-object", "-w", "--", path),
        cwd=root,
        label="auto-integrate:stale-snapshot-hash-untracked",
    )
    oid = result.stdout.strip()
    if result.returncode != 0 or not oid:
        stderr = (result.stderr or result.stdout).strip()[:200]
        raise RuntimeError(f"auto_integrate: snapshot could not hash {path}: {stderr}")
    mode = "100755" if os.access(absolute, os.X_OK) else "100644"
    return (mode, "blob", oid)


def _snapshot_build_tree(
    root: Path,
    entries: list[tuple[str, str, str, str]],
) -> str:
    groups: dict[str, list[tuple[str, str, str, str]]] = {}
    for path, mode, kind, oid in entries:
        head, _, rest = path.partition("/")
        groups.setdefault(head, []).append((rest, mode, kind, oid))
    rows: list[tuple[str, str, str, str]] = []
    for name, items in groups.items():
        rest, mode, kind, oid = items[0]
        if rest:
            subtree = _snapshot_build_tree(root, items)
            rows.append(("040000", "tree", subtree, name))
        else:
            rows.append((mode, kind, oid, name))
    payload = b"".join(
        f"{mode} {kind} {oid}\t{name}\0".encode("utf-8", errors="surrogateescape")
        for mode, kind, oid, name in rows
    )
    result = run_git(
        ("mktree", "-z"),
        cwd=root,
        label="auto-integrate:stale-snapshot-mktree",
        options=GitRunOptions(input_data=payload),
    )
    tree = result.stdout.strip()
    if result.returncode != 0 or not tree:
        stderr = (result.stderr or result.stdout).strip()[:200]
        raise RuntimeError(f"auto_integrate: snapshot tree could not be written: {stderr}")
    return tree


def _snapshot_commit(root: Path, tree: str, parents: tuple[str, ...]) -> str:
    args = [*COMMIT_PIN_CONFIG_ARGS, "commit-tree", tree]
    for parent in parents:
        args.extend(("-p", parent))
    result = run_git(
        args,
        cwd=root,
        label="auto-integrate:stale-snapshot-commit",
        options=GitRunOptions(
            env={
                "GIT_AUTHOR_NAME": "Ralph Workflow",
                "GIT_AUTHOR_EMAIL": "noreply@ralphworkflow.com",
                "GIT_COMMITTER_NAME": "Ralph Workflow",
                "GIT_COMMITTER_EMAIL": "noreply@ralphworkflow.com",
            },
            input_data="ralph stale-resolution work snapshot\n",
        ),
    )
    commit = result.stdout.strip()
    if result.returncode != 0 or not commit:
        stderr = (result.stderr or result.stdout).strip()[:200]
        raise RuntimeError(f"auto_integrate: snapshot commit could not be created: {stderr}")
    return commit


def _stale_resolution_ref_name(
    *,
    feature_name: str | None,
    head_sha: str,
    staged_tree: str,
    worktree_tree: str,
    owning_worktree: str,
) -> str:
    component = re.sub(r"[^A-Za-z0-9._-]+", "-", feature_name or "detached").strip("-._")
    component = (component or "detached")[:48]
    worktree_id = hashlib.sha256(owning_worktree.encode("utf-8")).hexdigest()[:8]
    return (
        f"refs/ralph-backup/{component}-{head_sha[:8]}-"
        f"{staged_tree[:8]}-{worktree_tree[:8]}-{worktree_id}"
    )


def preserve_dirt_commit(
    root: Path,
    head_sha: str,
    owning_worktree: str | None = None,
) -> str:
    backup_ref, _feature_sha = create_stale_resolution_snapshot(
        root,
        None,
        head_sha,
        owning_worktree,
    )
    return backup_ref


def _direct_list_ralph_backup_refs(common: Path) -> tuple[str, ...]:
    refs: list[str] = []
    for prefix in ("refs/rebase-backup", "refs/ralph-backup"):
        base = common / prefix
        if base.is_dir():
            refs.extend(
                f"{prefix}/{p.relative_to(base).as_posix()}" for p in base.rglob("*") if p.is_file()
            )
    packed = common / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("#") or line.startswith("^"):
                continue
            parts = line.split(maxsplit=1)
            if (
                len(parts) == _REFS_SPLIT_PARTS
                and (
                    parts[1].startswith("refs/rebase-backup/")
                    or parts[1].startswith("refs/ralph-backup/")
                )
                and parts[1] not in refs
            ):
                refs.append(parts[1])
    return tuple(sorted(refs))


def list_ralph_backup_refs(root: Path) -> tuple[str, ...]:
    try:
        from ralph.pipeline._auto_integrate_recovery_git_state import (
            common_git_dir,
            rebase_bookkeeping_dir,
        )

        common = common_git_dir(root) or rebase_bookkeeping_dir(root)
        if common is not None:
            return _direct_list_ralph_backup_refs(common)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.debug("Direct backup ref listing failed; falling back to git: {}", exc)
    result = run_git(
        ("for-each-ref", "--format=%(refname)", "-z", "refs/rebase-backup/", "refs/ralph-backup/"),
        cwd=root,
        label="auto-integrate:backup-ref-list",
    )
    if result.returncode != 0:
        return ()
    return tuple(name for name in result.stdout.split("\0") if name)


def prune_verified_landed_backup_refs(
    root: Path,
    is_landed: Callable[[str], bool],
) -> tuple[str, ...]:
    pruned: list[str] = []
    for ref in list_ralph_backup_refs(root):
        if not is_landed(ref):
            continue
        delete_rebase_backup_ref(root, ref)
        pruned.append(ref)
    return tuple(pruned)


def delete_rebase_backup_ref(root: Path, backup_ref: str | None) -> None:
    if backup_ref is None:
        return
    try:
        from ralph.pipeline._auto_integrate_recovery_git_state import (
            common_git_dir,
            rebase_bookkeeping_dir,
        )

        common = common_git_dir(root) or rebase_bookkeeping_dir(root)
        if common is not None:
            ref_file = common / backup_ref
            if ref_file.is_file():
                ref_file.unlink(missing_ok=True)
                return
    except OSError:
        pass
    try:
        result = run_git(
            ("update-ref", "-d", backup_ref),
            cwd=root,
            label="auto-integrate:backup-ref-delete",
        )
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("auto_integrate: backup-ref deletion failed: {}", exc)
        return
    if result.returncode not in (0, 1):
        logger.warning("auto_integrate: backup-ref deletion failed (rc={})", result.returncode)
