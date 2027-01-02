from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._said_once import warn_once
from ralph.git.agent_state import drop_agent_state_of_neither_side
from ralph.git.conflict_stage_entries import (
    ConflictStageEntries,
    conflict_stage_entries,
)
from ralph.git.errors import GitOperationError
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.hardening import COMMIT_PIN_CONFIG_ARGS
from ralph.git.ignored_local_files import save_before_fast_forward, save_ignored_files
from ralph.git.merge_obstructions import (
    clear_untracked_merge_obstructions,
    listed_paths,
    merge_refusal,
)
from ralph.git.no_longer_ignored import watching_ignored_files
from ralph.git.operations import _read_ref_from_disk, _resolve_gitdir_paths
from ralph.git.resolution_failure_cause import ResolutionFailureCause
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.git.worktree_state import checkout_that_set_aside
from ralph.pipeline import _terminal_emitter as terminal_emitter
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.probe import watch_a_checkout_move

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

_CONFLICT_MARKER_PREFIXES: tuple[str, ...] = ("<<<<<<< ", "=======", ">>>>>>> ")

_UNRESOLVED_CONFLICT_FENCES: frozenset[str] = frozenset({"<<<<<<< ", ">>>>>>> "})

DEFAULT_CONFLICT_MARKER_SIZE = 7

_MIN_GUESSED_FENCE = DEFAULT_CONFLICT_MARKER_SIZE

_UPDATE_WAITS: Final = "update waits"


def _fence_pattern(size: int) -> re.Pattern[str]:
    width = max(1, size)
    return re.compile(rf"^(?:<{{{width},}}|>{{{width},}})(?:[ \t]|$)")


_UNRESOLVED_FENCE_PATTERN = _fence_pattern(DEFAULT_CONFLICT_MARKER_SIZE)


def staged_conflict_marker_paths(repo_root: Path | str) -> list[str]:
    root = Path(repo_root)
    result = run_git(
        ("diff", "--cached", "--check"),
        cwd=root,
        label="git-staged-marker-check",
    )
    if result.returncode not in (0, 2):
        return ["<staged-marker-query-failed>"]
    reports: dict[str, list[int]] = {}
    for line in result.stdout.splitlines():
        head, marker, _rest = line.partition(": leftover conflict marker")
        if not marker:
            continue
        path, _, line_no = head.rpartition(":")
        if path:
            reports.setdefault(path, []).append(int(line_no) if line_no.isdigit() else 0)
    return [
        path
        for path, line_numbers in reports.items()
        if _staged_fence_reported(root, path, line_numbers)
    ]


def _staged_fence_reported(repo_root: Path, path: str, line_numbers: Sequence[int]) -> bool:
    if path.startswith('"'):
        return True
    try:
        blob = run_git(
            ("cat-file", "blob", f":0:{path}"),
            cwd=repo_root,
            label="git-staged-marker-line",
        )
    except (UnicodeDecodeError, ValueError):
        return True
    if blob.returncode != 0:
        return True
    lines = blob.stdout.split("\n")
    for line_no in line_numbers:
        if not 1 <= line_no <= len(lines):
            return True
        if lines[line_no - 1].startswith(("<", ">")):
            return True
    return False


def _readable_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    for bom, encoding in (
        (b"\xff\xfe\x00\x00", "utf-32-le"),
        (b"\x00\x00\xfe\xff", "utf-32-be"),
        (b"\xff\xfe", "utf-16-le"),
        (b"\xfe\xff", "utf-16-be"),
        (b"\xef\xbb\xbf", "utf-8-sig"),
    ):
        if data.startswith(bom):
            try:
                return data.decode(encoding)
            except (UnicodeDecodeError, UnicodeError):
                return None
    if b"\x00" in data:
        return data.replace(b"\x00", b"").decode("utf-8", errors="replace")
    return data.decode("utf-8", errors="replace")


def conflict_marker_sizes(repo_root: Path | str, paths: Sequence[str]) -> dict[str, int]:
    sizes: dict[str, int] = {}
    if not paths:
        return sizes
    try:
        result = run_git(
            ("check-attr", "-z", "conflict-marker-size", "--", *paths),
            cwd=Path(repo_root),
            label="git-conflict-marker-size",
        )
        if result.returncode != 0:
            return sizes
        fields = [field for field in result.stdout.split("\0") if field != ""]
        for index in range(0, len(fields) - 2, 3):
            path, _attribute, value = fields[index], fields[index + 1], fields[index + 2]
            if value.isdigit():
                sizes[path] = int(value)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError) as exc:
        logger.debug("git: could not read conflict-marker-size: {}", exc)
    return sizes


MERGE_STATE_NONE = "none"
MERGE_STATE_IN_PROGRESS = "in_progress"
MERGE_STATE_UNKNOWN = "unknown"

WORKTREE_FOUND = "found"
WORKTREE_NOT_CHECKED_OUT = "not_checked_out"
WORKTREE_QUERY_FAILED = "query_failed"

UNMERGED_PATH_QUERY_FAILED = "<unmerged-path-query-failed>"


@dataclass(frozen=True)
class UnmergedPathsObservation:
    paths: tuple[str, ...] = ()
    query_ok: bool = True

    @property
    def is_resolved(self) -> bool:
        return self.query_ok and len(self.paths) == 0


@dataclass(frozen=True)
class MergeResult:
    outcome: str
    reason: str | None = None
    blocked_paths: tuple[str, ...] = ()
    failure_cause: ResolutionFailureCause = ResolutionFailureCause.NONE


def merge_refusal_obstruction(result: MergeResult) -> tuple[str, ...] | None:
    if (
        result.outcome == "conflict"
        and result.blocked_paths
        and result.failure_cause is ResolutionFailureCause.CONTEXT_FAILURE
    ):
        return result.blocked_paths
    return None


def branch_exists(repo_root: Path | str, name: str) -> bool:
    repo_root_path = Path(repo_root)
    result = run_git(
        ("show-ref", "--verify", "--quiet", f"refs/heads/{name}"),
        cwd=repo_root_path,
        label="git-branch-exists",
    )
    return result.returncode == 0


_REV_PARSE_REF_ABSENT_RETURNCODE = 1


def observe_branch_sha(repo_root: Path | str, name: str) -> tuple[str | None, bool]:
    repo_root_path = Path(repo_root)
    ref_spec = name if name.startswith("refs/") else f"refs/heads/{name}"
    try:
        gitdir, commondir = _resolve_gitdir_paths(repo_root_path)
        if gitdir is not None:
            search_dirs = [gitdir]
            if commondir is not None and commondir != gitdir:
                search_dirs.append(commondir)
            direct_sha = _read_ref_from_disk(ref_spec, search_dirs)
            if direct_sha is not None:
                return direct_sha, True
            if ref_spec.startswith("refs/heads/"):
                return None, True
    except (OSError, ValueError) as exc:
        logger.debug("direct branch sha lookup failed: {}", exc)
    result = run_git(
        ("rev-parse", "--verify", "--quiet", ref_spec),
        cwd=repo_root_path,
        label="git-branch-sha",
    )
    if result.returncode == 0:
        return result.stdout.strip() or None, True
    return None, result.returncode == _REV_PARSE_REF_ABSENT_RETURNCODE


def branch_sha(repo_root: Path | str, name: str) -> str | None:
    sha, _query_ok = observe_branch_sha(repo_root, name)
    return sha


def is_ancestor(repo_root: Path | str, ancestor: str, descendant: str) -> bool:
    if ancestor and ancestor == descendant:
        return True
    repo_root_path = Path(repo_root)
    result = run_git(
        ("merge-base", "--is-ancestor", ancestor, descendant),
        cwd=repo_root_path,
        label="git-is-ancestor",
    )
    return result.returncode == 0


def _resolve_merge_git_dir(repo_root_path: Path) -> Path | None:
    try:
        gitdir, _commondir = _resolve_gitdir_paths(repo_root_path)
        if gitdir is not None and gitdir.is_dir():
            return gitdir
    except (OSError, ValueError) as exc:
        logger.debug("direct merge state lookup failed: {}", exc)
    result = run_git(
        ("rev-parse", "--git-dir"),
        cwd=repo_root_path,
        label="git-merge-progress:git-dir",
    )
    if result.returncode != 0:
        return None
    git_dir_raw = result.stdout.strip()
    git_dir = Path(git_dir_raw)
    if not git_dir.is_absolute():
        git_dir = (repo_root_path / git_dir).resolve()
    return git_dir


def merge_state(repo_root: Path | str) -> str:
    git_dir = _resolve_merge_git_dir(Path(repo_root))
    if git_dir is None:
        return MERGE_STATE_UNKNOWN
    if (git_dir / "MERGE_HEAD").exists():
        return MERGE_STATE_IN_PROGRESS
    return MERGE_STATE_NONE


def merge_in_progress(repo_root: Path | str) -> bool:
    return merge_state(repo_root) == MERGE_STATE_IN_PROGRESS


def merge_target_into_current(
    repo_root: Path | str, target: str, *, keep_conflicts: bool = False
) -> MergeResult:
    with watching_ignored_files(Path(repo_root)) as waits:
        if waits:
            return MergeResult(
                outcome="conflict",
                reason=waits,
                failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
            )
        return _merge_target_into_current(repo_root, target, keep_conflicts=keep_conflicts)


def _merge_target_into_current(
    repo_root: Path | str, target: str, *, keep_conflicts: bool = False
) -> MergeResult:
    repo_root_path = Path(repo_root)
    unsaved = save_ignored_files(repo_root_path, target)
    if unsaved:
        return MergeResult(
            outcome="conflict",
            reason=unsaved,
            failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
        )
    clear_untracked_merge_obstructions(repo_root_path, target)
    result = run_git(
        (*COMMIT_PIN_CONFIG_ARGS, "merge", "--no-edit", "--", target),
        cwd=repo_root_path,
        label="git-merge",
    )
    if result.returncode == 0:
        return MergeResult(outcome="success", failure_cause=ResolutionFailureCause.NONE)
    refusal = merge_refusal(f"{result.stdout}\n{result.stderr}")
    if not keep_conflicts and not abort_merge(repo_root_path):
        state = merge_state(repo_root_path)
        if state != MERGE_STATE_NONE:
            logger.warning(
                "conflicted merge not proven aborted in {} (merge state"
                " {}); later integrations will be blocked until it is"
                " resolved",
                repo_root_path,
                state,
            )
    if refusal is not None:
        reason, blocked = refusal
        return MergeResult(
            outcome="conflict",
            reason=reason,
            blocked_paths=blocked,
            failure_cause=ResolutionFailureCause.CONTEXT_FAILURE,
        )
    return MergeResult(outcome="conflict", failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT)


def unmerged_paths(repo_root: Path | str) -> list[str]:
    observed = observe_unmerged_paths(repo_root)
    if not observed.query_ok:
        return [UNMERGED_PATH_QUERY_FAILED]
    return list(observed.paths)


def observe_unmerged_paths(repo_root: Path | str) -> UnmergedPathsObservation:
    repo_root_path = Path(repo_root)
    try:
        result = run_git(
            ("ls-files", "-u", "-z"),
            cwd=repo_root_path,
            label="git-unmerged-paths",
        )
    except (
        subprocess.SubprocessError,
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        AttributeError,
    ) as exc:
        logger.debug("git: unmerged-path query failed in {}: {}", repo_root_path, exc)
        return UnmergedPathsObservation(query_ok=False)
    if result.returncode != 0:
        return UnmergedPathsObservation(query_ok=False)
    paths: dict[str, None] = {}
    for record in result.stdout.split("\0"):
        if not record:
            continue
        _metadata, separator, path = record.partition("\t")
        if not separator or not path:
            return UnmergedPathsObservation(query_ok=False)
        paths.setdefault(path, None)
    return UnmergedPathsObservation(tuple(paths), query_ok=True)


def stage_paths(repo_root: Path | str, paths: Sequence[str]) -> bool:
    root = Path(repo_root)
    present = [path for path in paths if (root / path).exists()]
    removed = [path for path in paths if not (root / path).exists()]
    if present:
        added = run_git(("add", "--", *present), cwd=root, label="git-add-resolved")
        if added.returncode != 0:
            return False
    if removed:
        deleted = run_git(
            ("rm", "--cached", "--ignore-unmatch", "-q", "--", *removed),
            cwd=root,
            label="git-rm-resolved",
        )
        if deleted.returncode != 0:
            return False
    return True


def paths_with_conflict_markers(repo_root: Path | str, paths: Sequence[str]) -> list[str]:
    repo_root_path = Path(repo_root)
    sizes = conflict_marker_sizes(repo_root_path, list(paths))
    reported: list[str] = []
    for path in paths:
        if (repo_root_path / path).is_dir():
            continue
        content = _readable_text(repo_root_path / path)
        if content is None:
            if (repo_root_path / path).exists():
                reported.append(path)
            continue
        pattern = (
            _fence_pattern(sizes[path])
            if path in sizes and sizes[path] < _MIN_GUESSED_FENCE
            else _UNRESOLVED_FENCE_PATTERN
        )
        if any(pattern.match(line) for line in content.splitlines()):
            reported.append(path)
    return reported


_MERGE_STATE_FILES: tuple[str, ...] = (
    "MERGE_HEAD",
    "MERGE_MSG",
    "MERGE_MODE",
    "MERGE_AUTOSTASH",
)


def _report_merge_commit_failure(reason: str, on_failure: Callable[[str], None] | None) -> bool:
    terminal_emitter.critical("{}", reason)
    if on_failure is not None:
        on_failure(reason)
    return False


def _read_merge_parents_and_message(git_dir: Path) -> tuple[tuple[str, ...], str]:
    git_ws = FsWorkspace(git_dir)
    if not git_ws.exists("MERGE_HEAD"):
        return (), ""
    raw_heads = git_ws.read("MERGE_HEAD")
    merge_parents = tuple(line.strip() for line in raw_heads.splitlines() if line.strip())
    merge_msg = git_ws.read("MERGE_MSG") if git_ws.exists("MERGE_MSG") else "Merge branch\n"
    return merge_parents, merge_msg


def _clear_merge_state_files(git_dir: Path) -> None:
    git_ws = FsWorkspace(git_dir)
    for name in _MERGE_STATE_FILES:
        if git_ws.exists(name):
            git_ws.delete(name)


def _plumbing_merge_commit(repo_root_path: Path, git_dir: Path) -> None:
    head_res = run_git(
        ("rev-parse", "--verify", "HEAD"),
        cwd=repo_root_path,
        label="git-rev-parse-head",
    )
    if head_res.returncode != 0 or not head_res.stdout.strip():
        raise GitOperationError(
            "commit_merge_in_progress",
            f"plumbing merge commit failed: unreadable HEAD ({head_res.stderr.strip()})",
        )
    head_sha = head_res.stdout.strip()
    merge_parents, merge_msg = _read_merge_parents_and_message(git_dir)
    if not merge_parents:
        raise GitOperationError(
            "commit_merge_in_progress",
            "plumbing merge commit failed: MERGE_HEAD missing or empty",
        )
    ref_res = run_git(
        ("symbolic-ref", "--quiet", "HEAD"),
        cwd=repo_root_path,
        label="git-symbolic-ref-head",
    )
    ref_name = (
        ref_res.stdout.strip() if ref_res.returncode == 0 and ref_res.stdout.strip() else "HEAD"
    )
    tree_res = run_git(("write-tree",), cwd=repo_root_path, label="git-write-tree")
    if tree_res.returncode != 0 or not tree_res.stdout.strip():
        raise GitOperationError(
            "commit_merge_in_progress",
            f"plumbing merge write-tree failed (exit {tree_res.returncode}): "
            f"{(tree_res.stderr or tree_res.stdout).strip()[:2000]}",
        )
    parent_args: list[str] = ["-p", head_sha]
    for parent in merge_parents:
        parent_args.extend(["-p", parent])
    commit_res = run_git(
        ("commit-tree", tree_res.stdout.strip(), *parent_args),
        cwd=repo_root_path,
        label="git-commit-tree",
        options=GitRunOptions(
            env={"GIT_REFLOG_ACTION": "ralph merge commit"},
            input_data=merge_msg,
        ),
    )
    if commit_res.returncode != 0 or not commit_res.stdout.strip():
        output = f"{commit_res.stdout}\n{commit_res.stderr}".strip()
        raise GitOperationError(
            "commit_merge_in_progress",
            f"plumbing merge commit-tree failed (exit {commit_res.returncode}): "
            f"{output[:2000] or 'merge completion unproven'}",
        )
    update_res = run_git(
        ("update-ref", ref_name, commit_res.stdout.strip(), head_sha),
        cwd=repo_root_path,
        label="git-update-ref-cas",
        options=GitRunOptions(env={"GIT_REFLOG_ACTION": "ralph merge commit"}),
    )
    if update_res.returncode != 0:
        output = f"{update_res.stdout}\n{update_res.stderr}".strip()
        raise GitOperationError(
            "commit_merge_in_progress",
            f"plumbing merge update-ref failed (exit {update_res.returncode}): "
            f"{output[:2000] or 'merge completion unproven'}",
        )
    _clear_merge_state_files(git_dir)
    if merge_state(repo_root_path) != MERGE_STATE_NONE:
        raise GitOperationError(
            "commit_merge_in_progress",
            "plumbing merge commit failed: merge state files remained after update-ref",
        )


def commit_merge_in_progress(
    repo_root: Path | str, *, on_failure: Callable[[str], None] | None = None
) -> bool:
    repo_root_path = Path(repo_root)
    git_dir = _resolve_merge_git_dir(repo_root_path)
    if git_dir is None or not (git_dir / "MERGE_HEAD").exists():
        return False
    try:
        drop_agent_state_of_neither_side(repo_root_path)
        _plumbing_merge_commit(repo_root_path, git_dir)
    except GitOperationError as exc:
        return _report_merge_commit_failure(str(exc), on_failure)
    return True


def abort_merge(repo_root: Path | str) -> bool:
    repo_root_path = Path(repo_root)
    state = merge_state(repo_root_path)
    if state == MERGE_STATE_NONE:
        return False
    result = run_git(
        ("merge", "--abort"),
        cwd=repo_root_path,
        label="git-merge-abort",
    )
    if result.returncode != 0:
        logger.warning(
            "git merge --abort failed in {} (merge state {}): {}",
            repo_root_path,
            state,
            result.stderr.strip() or result.stdout.strip() or "unknown error",
        )
        return False
    return True


def reset_keep(repo_root: Path | str, sha: str) -> None:
    with watching_ignored_files(Path(repo_root)) as waits:
        if waits:
            raise GitOperationError("reset_keep", waits)
        _reset_keep(repo_root, sha)


def _reset_keep(repo_root: Path | str, sha: str) -> None:
    unsaved = save_ignored_files(Path(repo_root), sha)
    if unsaved:
        raise GitOperationError("reset_keep", unsaved)
    result = run_git(("reset", "--keep", sha), cwd=Path(repo_root), label="git-reset-keep")
    if result.returncode != 0:
        raise GitOperationError("reset_keep", (result.stderr or result.stdout).strip())


def _paths_the_fast_forward_writes(root: Path, feature_sha: str) -> list[str]:
    compare = ("diff-tree", "-r", "--name-only", "--no-renames", "-z")
    try:
        return listed_paths(root, "moved", *compare, "HEAD", feature_sha)
    except (subprocess.SubprocessError, OSError, RuntimeError, ValueError):
        return []


def fast_forward_via_worktree(worktree_root: Path | str, feature_sha: str) -> bool:
    with watching_ignored_files(Path(worktree_root)) as waits:
        if waits:
            warn_once(_UPDATE_WAITS, Path(worktree_root), waits)
            return False
        return _fast_forward_via_worktree(worktree_root, feature_sha)


def _fast_forward_via_worktree(worktree_root: Path | str, feature_sha: str) -> bool:
    worktree_root_path = Path(worktree_root)
    saved = save_before_fast_forward(worktree_root_path, feature_sha)
    if saved is None:
        return False
    try:
        with watch_a_checkout_move(
            worktree_root_path,
            lambda: _paths_the_fast_forward_writes(worktree_root_path, feature_sha),
        ):
            result = run_git(
                (*COMMIT_PIN_CONFIG_ARGS, "merge", "--ff-only", feature_sha),
                cwd=worktree_root_path,
                label="git-merge-ff-only",
                call_class="mutation",
            )
    except GIT_CALL_FAILURES:
        saved.announce()
        raise
    if result.returncode == 0:
        saved.announce()
        return True
    if merge_refusal(f"{result.stdout}\n{result.stderr}") is None:
        saved.drop_unless_replaced()
    else:
        saved.drop()
    return False


def compare_and_swap_branch(
    repo_root: Path | str,
    target: str,
    expected_old_sha: str,
    new_sha: str,
) -> bool:
    repo_root_path = Path(repo_root)
    result = run_git(
        (*COMMIT_PIN_CONFIG_ARGS, "update-ref", f"refs/heads/{target}", new_sha, expected_old_sha),
        cwd=repo_root_path,
        label="git-update-ref-cas",
        call_class="mutation",
    )
    return result.returncode == 0


def worktree_lookup(repo_root: Path | str, branch: str) -> tuple[str, Path | None]:
    repo_root_path = Path(repo_root)
    result = run_git(
        ("worktree", "list", "--porcelain"),
        cwd=repo_root_path,
        label="git-worktree-list",
    )
    if result.returncode != 0:
        logger.warning(
            "git worktree list failed in {}: {}",
            repo_root_path,
            result.stderr.strip() or result.stdout.strip() or "unknown error",
        )
        return WORKTREE_QUERY_FAILED, None
    branch_line = f"branch refs/heads/{branch}"
    lines = result.stdout.splitlines()
    current_path: Path | None = None
    main_path: Path | None = None
    for raw_line in lines:
        line = raw_line.strip()
        if line.startswith("worktree "):
            current_path = Path(line.split(" ", 1)[1])
            main_path = main_path or current_path
        elif line == branch_line and current_path is not None:
            return WORKTREE_FOUND, current_path
    if main_path is None or "detached" not in lines:
        return WORKTREE_NOT_CHECKED_OUT, None
    try:
        set_aside = checkout_that_set_aside(repo_root_path, main_path, branch)
    except (OSError, ValueError) as exc:
        logger.debug("git's state of the worktrees of {} is unreadable: {}", main_path, exc)
        return WORKTREE_QUERY_FAILED, None
    return (WORKTREE_FOUND if set_aside else WORKTREE_NOT_CHECKED_OUT), set_aside


def worktree_for_branch(repo_root: Path | str, branch: str) -> Path | None:
    _verdict, path = worktree_lookup(repo_root, branch)
    return path


__all__ = [
    "MERGE_STATE_IN_PROGRESS",
    "MERGE_STATE_NONE",
    "MERGE_STATE_UNKNOWN",
    "UNMERGED_PATH_QUERY_FAILED",
    "WORKTREE_FOUND",
    "WORKTREE_NOT_CHECKED_OUT",
    "WORKTREE_QUERY_FAILED",
    "ConflictStageEntries",
    "MergeResult",
    "UnmergedPathsObservation",
    "abort_merge",
    "branch_exists",
    "branch_sha",
    "compare_and_swap_branch",
    "conflict_stage_entries",
    "fast_forward_via_worktree",
    "is_ancestor",
    "merge_in_progress",
    "merge_refusal_obstruction",
    "merge_state",
    "merge_target_into_current",
    "observe_unmerged_paths",
    "paths_with_conflict_markers",
    "reset_keep",
    "stage_paths",
    "unmerged_paths",
    "worktree_for_branch",
    "worktree_lookup",
]
