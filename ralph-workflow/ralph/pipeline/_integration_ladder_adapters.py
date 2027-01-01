from __future__ import annotations

import errno
import os
import tarfile
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._own_repository import folder_with_git
from ralph.pipeline.integration_observation import InProgressKind, read_in_progress_kind

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.pipeline._integration_ladder_seams import (
        EnvironmentFailure,
        FollowResult,
        LandResult,
    )

_HOOKS_DISABLED: Final[tuple[str, ...]] = ("-c", "core.hooksPath=/dev/null")
_HEX_LEN: Final[int] = 40
_STAGED_PATCH: Final[str] = ".staged.patch"


_PRIVATE_TOP_LEVEL_LOCKS: Final[tuple[str, ...]] = (
    "index.lock",
    "HEAD.lock",
    "ORIG_HEAD.lock",
    "MERGE_HEAD.lock",
    "FETCH_HEAD.lock",
)

_SHARED_TOP_LEVEL_LOCKS: Final[tuple[str, ...]] = (
    "packed-refs.lock",
    "config.lock",
    "shallow.lock",
)

_LADDER_LOCK_OPERATION: Final[str] = "integration-ladder:remove-stale-locks"
_STALE_LOCK_AGE_S: Final[float] = 10.0


def _is_there(place: Path) -> bool:
    try:
        place.lstat()
    except OSError:
        return False
    return True


def _wrote_patch(top: Path, dest: Path, paths: tuple[str, ...], *which: str) -> bool:
    from ralph.git._diff_options import APPLICABLE_PATCH_ARGS
    from ralph.git.subprocess_runner import run_git

    written = run_git(
        (
            "diff",
            *APPLICABLE_PATCH_ARGS,
            *which,
            f"--output={dest.resolve()}",
            "HEAD",
            "--",
            *paths,
        ),
        cwd=top,
        label="integration-ladder:write-patch",
    )
    return written.returncode == 0


def _paths_in(patch: Path, top: Path) -> frozenset[str]:
    from ralph.git._diff_options import APPLY_PATCH_ARGS
    from ralph.git.subprocess_runner import run_git

    if patch.stat().st_size == 0:
        return frozenset()
    listed = run_git(
        ("apply", "--numstat", "-z", *APPLY_PATCH_ARGS, str(patch.resolve())),
        cwd=top,
        label="integration-ladder:read-patch",
    )
    if listed.returncode != 0:
        raise RuntimeError(f"{patch} could not be read: {listed.stderr.strip()}")
    return frozenset(row.split("\t", 2)[2] for row in listed.stdout.split("\0") if row)


def _walk_lock_files(base: Path) -> list[Path]:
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
        found.extend(here / name for name in filenames if name.endswith(".lock"))
    return sorted(found)


def _ladder_lock_candidates(git_dir: Path, common_dir: Path) -> list[Path]:
    same_dir = git_dir == common_dir
    names = _PRIVATE_TOP_LEVEL_LOCKS + (_SHARED_TOP_LEVEL_LOCKS if same_dir else ())
    candidates = [git_dir / name for name in names]
    candidates.extend(_walk_lock_files(git_dir / "refs"))
    candidates.extend(_walk_lock_files(git_dir / "logs"))
    if not same_dir:
        candidates.extend(common_dir / name for name in _SHARED_TOP_LEVEL_LOCKS)
        candidates.extend(_walk_lock_files(common_dir / "refs"))
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in candidates:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def reap_ladder_stale_locks(git_dir: Path, common_dir: Path) -> tuple[str, ...]:
    from ralph.git.lock_recovery import (
        lock_has_no_live_holder,
        lock_path_is_reapable,
        recover_stale_git_lock,
    )

    removed: list[str] = []
    for lock_path in _ladder_lock_candidates(git_dir, common_dir):
        try:
            if not lock_path.exists() or not lock_path_is_reapable(lock_path):
                continue
            if (time.time() - lock_path.stat().st_mtime) < _STALE_LOCK_AGE_S:
                continue
            owner = git_dir if lock_path.is_relative_to(git_dir) else common_dir
            if lock_has_no_live_holder(lock_path, owner, common_dir) != "dead":
                continue
            contention = FileExistsError(
                errno.EEXIST, f"Unable to create '{lock_path}': File exists."
            )
            if (
                recover_stale_git_lock(_LADDER_LOCK_OPERATION, contention)
                and not lock_path.exists()
            ):
                removed.append(str(lock_path.relative_to(owner)))
        except OSError:
            continue
    return tuple(removed)


def _landing_refusal(path: Path, current: str, expected_sha: str, sha: str) -> LandResult | None:
    if current != expected_sha:
        return "target-moved"
    from ralph.git.subprocess_runner import run_git

    descends = run_git(
        ("merge-base", "--is-ancestor", current, sha),
        cwd=path,
        label="git-is-ancestor",
    )
    return None if descends.returncode == 0 else "not-fast-forward"


def _moved_with_its_checkout(path: Path, target: str, sha: str) -> bool | None:
    from ralph.git.git_call_policy import GIT_CALL_FAILURES
    from ralph.git.merge import WORKTREE_QUERY_FAILED, fast_forward_via_worktree
    from ralph.pipeline._auto_integrate_reclaim import target_worktree_lookup
    from ralph.pipeline.open_operation import open_operation

    verdict, owner = target_worktree_lookup(path, target)
    if verdict == WORKTREE_QUERY_FAILED:
        return False
    if owner is None:
        return None
    try:
        return not open_operation(owner) and fast_forward_via_worktree(owner, sha)
    except GIT_CALL_FAILURES as exc:
        logger.warning("The checkout of {} in {} could not be updated: {}", target, owner, exc)
        return False


class _ProductionGitPlumbing:
    def changed_paths(self, root: Path) -> tuple[str, ...] | None:
        from ralph.git.hardening import parse_porcelain_z
        from ralph.git.subprocess_runner import run_git

        result = run_git(
            (
                "-c",
                "status.renames=false",
                "status",
                "--porcelain",
                "-z",
                "--untracked-files=all",
            ),
            cwd=root,
            label="integration-ladder:changed-paths",
        )
        if result.returncode != 0:
            return None
        paths: list[str] = []
        for entry in parse_porcelain_z(result.stdout):
            if entry.path.startswith(".agent/"):
                continue
            if entry.rename_source is not None and entry.rename_source.startswith(".agent/"):
                continue
            paths.append(entry.path)
        return tuple(paths)

    def head_sha(self, root: Path) -> str | None:
        with suppress(Exception):
            from ralph.git.operations import get_head_sha

            return get_head_sha(root)
        from ralph.git.subprocess_runner import run_git

        result = run_git(
            ("rev-parse", "--verify", "HEAD"),
            cwd=root,
            label="integration-ladder:head-sha",
        )
        sha = result.stdout.strip()
        return sha if result.returncode == 0 and sha else None

    def target_sha(self, root: Path, target: str) -> str | None:
        clean = target.strip() if target else ""
        if not clean:
            return None
        with suppress(OSError):
            from ralph.pipeline._auto_integrate_recovery_git_state import (
                common_git_dir,
                rebase_bookkeeping_dir,
            )

            common = common_git_dir(root) or rebase_bookkeeping_dir(root)
            if common is not None:
                ref_file = common / "refs" / "heads" / clean
                if ref_file.is_file():
                    sha = ref_file.read_text(encoding="utf-8", errors="replace").strip()
                    if len(sha) == _HEX_LEN and all(c in "0123456789abcdefABCDEF" for c in sha):
                        return sha
        from ralph.git.subprocess_runner import run_git

        result = run_git(
            ("rev-parse", "--verify", f"refs/heads/{clean}"),
            cwd=root,
            label="integration-ladder:target-sha",
        )
        sha = result.stdout.strip()
        return sha if result.returncode == 0 and sha else None

    def commit_dirt(self, root: Path, head_sha: str, owning_worktree: str | None) -> str | None:
        from ralph.pipeline.auto_integrate_backup_refs import preserve_dirt_commit

        try:
            return preserve_dirt_commit(root, head_sha, owning_worktree)
        except RuntimeError as exc:
            logger.warning("integration ladder: uncommitted work was not saved: {}", exc)
            return None

    def ref_is_readable(self, root: Path, ref: str) -> bool:
        from ralph.git.subprocess_runner import run_git

        result = run_git(
            ("cat-file", "-e", ref),
            cwd=root,
            label="integration-ladder:ref-readable",
        )
        return result.returncode == 0

    def prune_landed_backup_refs(
        self, root: Path, is_landed: Callable[[str], bool]
    ) -> tuple[str, ...]:
        from ralph.pipeline.auto_integrate_backup_refs import (
            prune_verified_landed_backup_refs,
        )

        return prune_verified_landed_backup_refs(root, is_landed)

    def write_patch(self, root: Path, paths: tuple[str, ...], dest: Path) -> bool:
        top = folder_with_git(root) or root
        staged = dest.with_suffix(_STAGED_PATCH)
        if not _wrote_patch(top, dest, paths) or not _wrote_patch(
            top, staged, paths, "--cached", "--diff-filter=u"
        ):
            return False
        deleted = {path for path in paths if not _is_there(top / path)}
        return deleted <= _paths_in(dest, top) | _paths_in(staged, top)

    def archive_paths(self, root: Path, paths: tuple[str, ...], dest: Path) -> bool:
        top = folder_with_git(root) or root
        existing = [path for path in paths if _is_there(top / path)]
        try:
            with tarfile.open(dest, "w") as archive:
                for path in existing:
                    archive.add(top / path, arcname=path)
            with tarfile.open(dest) as archive:
                saved = frozenset(archive.getnames())
        except (OSError, tarfile.TarError):
            return False
        return saved.issuperset(path.rstrip("/") for path in existing)

    def restore_tree_to_head(self, root: Path) -> bool:
        from ralph.git.hardening import COMMIT_PIN_CONFIG_ARGS
        from ralph.git.ignored_local_files import save_ignored_files
        from ralph.git.subprocess_runner import run_git
        from ralph.pipeline._index_flag_records import read_index_flag_dirt

        hidden = read_index_flag_dirt(root)
        if not hidden.is_known_good or hidden.require_known().changed_paths:
            logger.warning(
                "integration ladder: the files in {} are not reset, because some hold edits that "
                "git is told not to show, or git could not tell",
                root,
            )
            return False
        if save_ignored_files(root, "HEAD", untracked_too=True):
            return False
        read = run_git(
            ("read-tree", "HEAD"),
            cwd=root,
            label="integration-ladder:read-tree-head",
        )
        if read.returncode != 0:
            return False
        checkout = run_git(
            (*COMMIT_PIN_CONFIG_ARGS, *_HOOKS_DISABLED, "checkout-index", "-f", "-a"),
            cwd=root,
            label="integration-ladder:checkout-index-force",
        )
        return checkout.returncode == 0

    def abort_operation(self, root: Path, kind: InProgressKind) -> bool:
        from ralph.git.subprocess_runner import run_git

        command: tuple[str, ...] | None = {
            InProgressKind.REBASE: ("rebase", "--abort"),
            InProgressKind.MERGE: ("merge", "--abort"),
            InProgressKind.CHERRY_PICK: ("cherry-pick", "--abort"),
            InProgressKind.REVERT: ("revert", "--abort"),
            InProgressKind.AM: ("am", "--abort"),
            InProgressKind.SEQUENCER: ("cherry-pick", "--quit"),
        }.get(kind)
        if command is None:
            return False
        result = run_git(
            (*_HOOKS_DISABLED, *command),
            cwd=root,
            label="integration-ladder:abort-operation",
        )
        return result.returncode == 0

    def remove_operation_state(self, root: Path, kind: InProgressKind) -> bool:
        git_dir = self._git_dir(root)
        if git_dir is None:
            return False
        candidates: dict[InProgressKind, tuple[str, ...]] = {
            InProgressKind.REBASE: ("rebase-merge", "rebase-apply"),
            InProgressKind.MERGE: ("MERGE_HEAD", "MERGE_MSG", "MERGE_MODE"),
            InProgressKind.CHERRY_PICK: ("CHERRY_PICK_HEAD",),
        }
        removed = False
        for name in candidates.get(kind, ()):
            target = git_dir / name
            try:
                if target.is_dir():
                    import shutil

                    shutil.rmtree(target)
                    removed = True
                elif target.is_file():
                    target.unlink()
                    removed = True
            except OSError:
                continue
        return removed

    def reset_hard(self, root: Path, revision: str) -> bool:
        from ralph.git.ignored_local_files import save_ignored_files
        from ralph.git.subprocess_runner import run_git

        if save_ignored_files(root, revision, untracked_too=True):
            return False
        result = run_git(
            (*_HOOKS_DISABLED, "reset", "--hard", revision),
            cwd=root,
            label="integration-ladder:reset-hard",
        )
        return result.returncode == 0

    def remove_stale_locks(self, root: Path) -> tuple[str, ...]:
        git_dir = self._git_dir(root)
        if git_dir is None:
            return ()
        common_dir = self._git_common_dir(root) or git_dir
        return reap_ladder_stale_locks(git_dir, common_dir)

    def set_safe_directory(self, root: Path) -> bool:
        from ralph.git.subprocess_runner import run_git

        result = run_git(
            ("config", "--global", "--add", "safe.directory", str(Path(root).resolve())),
            cwd=root,
            label="integration-ladder:safe-directory",
        )
        return result.returncode == 0

    def repair_gitdir(self, root: Path) -> bool:
        return self._git_dir(root) is not None

    def land_in_worktree(
        self, root: Path, path: Path, target: str, expected_sha: str
    ) -> LandResult:
        from ralph.git.subprocess_runner import run_git

        sha: str | None = None
        with suppress(Exception):
            from ralph.git.operations import get_head_sha

            sha = get_head_sha(path)
        if not sha:
            tip = run_git(
                ("rev-parse", "HEAD"),
                cwd=path,
                label="integration-ladder:fresh-tip",
            )
            sha = tip.stdout.strip()
            if tip.returncode != 0 or not sha:
                return "tip-unreadable"
        if sha == expected_sha:
            return "landed-already"
        current = self.target_sha(root, target)
        if current is None:
            return "target-unreadable"
        refusal = _landing_refusal(path, current, expected_sha, sha)
        if refusal is not None:
            return refusal
        moved = _moved_with_its_checkout(path, target, sha)
        if moved is None:
            landed = run_git(
                ("update-ref", "--no-deref", f"refs/heads/{target}", sha, current),
                cwd=path,
                label="integration-ladder:land-from-fresh",
            )
            moved = landed.returncode == 0
        elif not moved:
            return "target-held"
        return "landed" if moved and self.target_sha(root, target) == sha else "update-failed"

    def follow_target(self, root: Path, target: str) -> FollowResult:
        from ralph.git.ignored_local_files import LocalFileNotSavedError
        from ralph.git.merge import fast_forward_via_worktree

        own_tip = self.head_sha(root)
        target_tip = self.target_sha(root, target)
        if own_tip is None or target_tip is None:
            return "git-gave-no-answer"
        if own_tip == target_tip:
            return "already-on-the-target"
        reason = self._why_not_to_move(root, own_tip, target_tip)
        if reason is not None:
            return reason
        with suppress(LocalFileNotSavedError):
            if fast_forward_via_worktree(root, target_tip):
                return "moved"
        return "git-refused"

    def _why_not_to_move(self, root: Path, own_tip: str, target_tip: str) -> FollowResult | None:
        from ralph.git.subprocess_runner import run_git

        operation = read_in_progress_kind(root)
        if operation.is_known_good and operation.value is not InProgressKind.NONE:
            return "operation-in-progress"
        contained = run_git(
            ("merge-base", "--is-ancestor", own_tip, target_tip), cwd=root, label="git-is-ancestor"
        )
        if contained.returncode == 1:
            return "own-commits-not-in-the-target"
        paths = self.changed_paths(root)
        if not operation.is_known_good or contained.returncode != 0 or paths is None:
            return "git-gave-no-answer"
        return "uncommitted-changes" if paths else None

    def remote_reachable(self, root: Path, remote: str) -> bool:
        from ralph.git.subprocess_runner import run_git

        result = run_git(
            ("ls-remote", "--heads", remote),
            cwd=root,
            label="integration-ladder:remote-probe",
        )
        return result.returncode == 0

    def _git_dir(self, root: Path) -> Path | None:
        return self._rev_parse_dir(root, "--git-dir")

    def _git_common_dir(self, root: Path) -> Path | None:
        return self._rev_parse_dir(root, "--git-common-dir")

    def _rev_parse_dir(self, root: Path, flag: str) -> Path | None:
        from ralph.git.subprocess_runner import run_git

        result = run_git(
            ("rev-parse", flag),
            cwd=root,
            label=f"integration-ladder:rev-parse{flag}",
        )
        raw = result.stdout.strip()
        if result.returncode != 0 or not raw:
            return None
        git_dir = Path(raw)
        return git_dir if git_dir.is_absolute() else Path(root) / git_dir


class _ProductionFileQuarantine:
    def rename_into_quarantine(self, root: Path, quarantine_dir: Path, path: str) -> str | None:
        source = root / path
        dest = quarantine_dir / path
        try:
            os.renames(source, dest)
        except OSError:
            return None
        return str(dest)

    def path_is_readable(self, path: Path) -> bool:
        try:
            with path.open("rb") as handle:
                handle.read(1)
        except OSError:
            return False
        return True

    def alternative_state_dir(self, root: Path) -> Path | None:
        del root
        try:
            return Path(tempfile.mkdtemp(prefix="ralph-ladder-state-"))
        except OSError:
            return None


class _ProductionEnvironmentProbe:
    def failure_class(self, root: Path, *, remote: str) -> EnvironmentFailure | None:
        from ralph.git.subprocess_runner import run_git

        failure: EnvironmentFailure | None = None
        probe = run_git(
            ("rev-parse", "--is-inside-work-tree"),
            cwd=root,
            label="integration-ladder:env-probe",
        )
        if probe.returncode != 0:
            if "safe.directory" in probe.stderr:
                failure = "safe_directory"
            elif not (Path(root) / ".git").exists():
                failure = "missing_gitdir"
        else:
            failure = self._write_failure(root)
            if failure is None:
                remote_probe = run_git(
                    ("ls-remote", "--heads", remote),
                    cwd=root,
                    label="integration-ladder:remote-probe",
                )
                if remote_probe.returncode != 0:
                    failure = "remote_down"
        return failure

    @staticmethod
    def _write_failure(root: Path) -> EnvironmentFailure | None:
        write_probe = Path(root) / ".agent" / ".ladder-write-probe"
        try:
            write_probe.parent.mkdir(parents=True, exist_ok=True)
            with write_probe.open("wb") as handle:
                handle.write(b"probe")
            write_probe.unlink()
        except OSError as exc:
            if exc.errno == errno.EROFS:
                return "read_only_fs"
            if exc.errno == errno.ENOSPC:
                return "disk_full"
        return None


_PRODUCTION_GIT = _ProductionGitPlumbing()
_PRODUCTION_FS = _ProductionFileQuarantine()
_PRODUCTION_ENV = _ProductionEnvironmentProbe()
