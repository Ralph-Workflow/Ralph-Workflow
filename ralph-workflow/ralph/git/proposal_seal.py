from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from git import Repo
from git.exc import GitCommandError, GitError
from loguru import logger

from ralph.checked_accessors import as_str
from ralph.git._diff_options import EVERY_CHANGE_ARGS
from ralph.git.agent_state import keep_agent_state_of_head
from ralph.git.diff_entry import DiffEntry
from ralph.git.git_command_queue import route_git_method
from ralph.git.no_longer_ignored import leave_out_of_the_index
from ralph.git.proposal_preflight_error import ProposalPreflightError
from ralph.git.proposal_seal_error import ProposalSealError
from ralph.git.run_start_files import add_hidden_new_files, hidden_new_files
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

_DIFF_TREE_MIN_FIELDS: int = 5
_NUMSTAT_MIN_FIELDS: int = 3
_NUMSTAT_PATH_INDEX: int = 2
_REF_PARTITION_COUNT: int = 2

_MAX_CONTENT_SCAN_BYTES: int = 1_000_000
_BINARY_SNIFF_BYTES: int = 8000

_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_PROPOSAL_ADDED_STATUSES: frozenset[str] = frozenset({"A", "R", "C"})
_BASELINE_REF_PREFIX = "refs/ralph/baselines/"
_BASELINE_INDEX_REF_PREFIX = "refs/ralph/baseline-index/"
_PROPOSAL_REF_PREFIX = "refs/ralph/proposals/"
_ROLLBACK_COMPLETION_REF_PREFIX = "refs/ralph/rollback-completions/"


@dataclass(frozen=True)
class Seal:
    ref: str
    commit_sha: str
    tree_sha: str
    base_sha: str | None = None

    @property
    def diff_base(self) -> str:
        return self.base_sha or _EMPTY_TREE


def _open_repo(repo_root: Path | str) -> Repo:
    return Repo(Path(repo_root).resolve())


_GITLINK_MODE = "160000"


def declared_submodule_paths(repo: Repo, root_path: Path) -> frozenset[str]:
    gitmodules = root_path / ".gitmodules"
    if not gitmodules.is_file():
        return frozenset()
    try:
        listing = route_git_method(
            repo,
            "config",
            ("--file", str(gitmodules), "--get-regexp", r"^submodule\..*\.path$"),
        )
    except GitCommandError:
        return frozenset()
    return frozenset(
        line.split(" ", 1)[1].strip() for line in str(listing).splitlines() if " " in line
    )


def drop_undeclared_gitlinks(repo: Repo, root_path: Path) -> tuple[str, ...]:
    staged = str(route_git_method(repo, "ls_files", ("-s",)))
    declared = declared_submodule_paths(repo, root_path)
    nested = [
        line.split("\t", 1)[1]
        for line in staged.splitlines()
        if line.startswith(f"{_GITLINK_MODE} ") and "\t" in line
    ]
    dropped = tuple(path for path in nested if path not in declared)
    for path in dropped:
        logger.warning(
            "Leaving nested git repository {} out of the proposal: it is not a declared "
            "submodule, so committing it would record a scratch checkout as a gitlink",
            path,
        )
        route_git_method(repo, "rm", ("--cached", "-f", "-q", "--ignore-unmatch", "--", path))
    return dropped


def seal_pending(repo_root: Path | str, run_id: str, iteration: int | str) -> Seal:
    root_path = Path(repo_root).resolve()
    with _open_repo(root_path) as repo:
        ref = f"refs/ralph/proposals/{run_id}/{iteration}"
        parent_sha: str | None = None
        try:
            head_obj = route_git_method(repo, "rev_parse", ("--verify", "HEAD"))
            parent_sha = str(head_obj).strip()
        except GitCommandError:
            parent_sha = None

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_index_path = Path(tmp_dir) / "proposal_index"
            real_index_path = Path(repo.index.path)
            if DEFAULT_FILE_BACKEND.exists(real_index_path):
                shutil.copy2(real_index_path, tmp_index_path)

            try:
                with repo.git.custom_environment(GIT_INDEX_FILE=str(tmp_index_path)):
                    created = hidden_new_files(root_path)
                    route_git_method(repo, "add", ("-A" if created is None else "-u",))
                    if created:
                        add_hidden_new_files(repo, created)
                    keep_agent_state_of_head(partial(route_git_method, repo))
                    drop_undeclared_gitlinks(repo, root_path)
                    leave_out_of_the_index(root_path, partial(route_git_method, repo))
                    tree_sha_obj = route_git_method(repo, "write_tree")
                    tree_sha = str(tree_sha_obj).strip()
            except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
                raise ProposalSealError(f"Failed to seal tree into temporary index: {exc}") from exc

            commit_msg = f"proposal seal: {run_id}/{iteration}"
            commit_args: list[str] = [tree_sha]
            if parent_sha is not None:
                commit_args.extend(["-p", parent_sha])
            commit_args.extend(["-m", commit_msg])

            try:
                with repo.git.custom_environment(
                    GIT_AUTHOR_NAME="Ralph Workflow",
                    GIT_AUTHOR_EMAIL="noreply@ralphworkflow.com",
                    GIT_COMMITTER_NAME="Ralph Workflow",
                    GIT_COMMITTER_EMAIL="noreply@ralphworkflow.com",
                ):
                    commit_sha_obj = route_git_method(repo, "commit_tree", commit_args)
                commit_sha = str(commit_sha_obj).strip()
                route_git_method(repo, "update_ref", (ref, commit_sha))
            except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
                raise ProposalSealError(f"Failed to create proposal commit/ref: {exc}") from exc

        return Seal(ref=ref, commit_sha=commit_sha, tree_sha=tree_sha, base_sha=parent_sha)


def _changed_entries(repo: Repo, base: str, tree: str) -> object:
    return route_git_method(
        repo,
        "diff_tree",
        (
            "-r",
            "-z",
            "--raw",
            "--no-abbrev",
            "--no-renames",
            *EVERY_CHANGE_ARGS,
            base,
            tree,
        ),
        {"stdout_as_string": False},
    )


def is_the_approved_change(
    repo_root: Path,
    *,
    approved_base: str,
    approved_tree: str,
    base: str,
    tree: str,
) -> bool:
    descends = run_git(
        ("merge-base", "--is-ancestor", approved_base, base),
        cwd=repo_root,
        label="git-approved-base-is-ancestor",
    )
    if descends.returncode != 0:
        return False
    with _open_repo(repo_root) as repo:
        return _changed_entries(repo, approved_base, approved_tree) == _changed_entries(
            repo, base, tree
        )


def _baseline_index_ref(baseline_ref: str) -> str:
    if not baseline_ref.startswith(_BASELINE_REF_PREFIX):
        raise ProposalPreflightError(f"Baseline ref {baseline_ref!r} is not a Ralph baseline ref")
    return _BASELINE_INDEX_REF_PREFIX + baseline_ref.removeprefix(_BASELINE_REF_PREFIX)


def seal_baseline(repo_root: Path | str, run_id: str, *, force: bool = False) -> Seal | None:
    root_path = Path(repo_root).resolve()
    with _open_repo(root_path) as repo:
        if not force:
            status_obj = route_git_method(repo, "status", ("--porcelain", "-uall"))
            if not str(status_obj).strip():
                return None

        ref = f"refs/ralph/baselines/{run_id}"
        index_ref = _baseline_index_ref(ref)
        parent_sha: str | None = None
        try:
            head_obj = route_git_method(repo, "rev_parse", ("--verify", "HEAD"))
            parent_sha = str(head_obj).strip()
        except GitCommandError:
            parent_sha = None

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_index_path = Path(tmp_dir) / "baseline_index"
            real_index_path = Path(repo.index.path)
            if DEFAULT_FILE_BACKEND.exists(real_index_path):
                shutil.copy2(real_index_path, tmp_index_path)

            try:
                with repo.git.custom_environment(GIT_INDEX_FILE=str(tmp_index_path)):
                    index_tree_obj = route_git_method(repo, "write_tree")
                    index_tree_sha = str(index_tree_obj).strip()
                    route_git_method(repo, "add", ("-A",))
                    route_git_method(
                        repo, "rm", ("-r", "--cached", "--ignore-unmatch", "--", ".agent")
                    )
                    drop_undeclared_gitlinks(repo, root_path)
                    tree_sha_obj = route_git_method(repo, "write_tree")
                    tree_sha = str(tree_sha_obj).strip()
            except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
                raise ProposalSealError(f"Failed to seal baseline tree: {exc}") from exc

            commit_msg = f"baseline seal: {run_id}"
            commit_args: list[str] = [tree_sha]
            if parent_sha is not None:
                commit_args.extend(["-p", parent_sha])
            commit_args.extend(["-m", commit_msg])

            try:
                commit_sha_obj = route_git_method(repo, "commit_tree", commit_args)
                commit_sha = str(commit_sha_obj).strip()
                route_git_method(repo, "update_ref", (index_ref, index_tree_sha))
                route_git_method(repo, "update_ref", (ref, commit_sha))
            except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
                raise ProposalSealError(f"Failed to create baseline commit/ref: {exc}") from exc

        return Seal(ref=ref, commit_sha=commit_sha, tree_sha=tree_sha)


def _collect_binary_paths(repo: Repo, base: str, ref: str) -> set[str]:
    binary_paths: set[str] = set()
    try:
        raw_numstat_obj = route_git_method(
            repo,
            "diff_tree",
            ("-r", "-z", "--numstat", "--no-commit-id", *EVERY_CHANGE_ARGS, base, ref),
        )
        raw_numstat = str(raw_numstat_obj)
        if raw_numstat:
            for record in raw_numstat.split("\0"):
                if not record.strip():
                    continue
                fields = record.split("\t")
                if len(fields) >= _NUMSTAT_MIN_FIELDS and fields[0] == "-" and fields[1] == "-":
                    binary_paths.add(fields[_NUMSTAT_PATH_INDEX])
    except (GitCommandError, OSError, ValueError) as exc:
        logger.debug("Failed collecting binary paths: {}", exc)
    return binary_paths


def _collect_base_tree_paths(repo: Repo, base: str) -> frozenset[str] | None:
    try:
        raw_obj = route_git_method(
            repo,
            "ls_tree",
            ("-r", "--name-only", "--full-tree", "-z", base),
        )
    except (GitCommandError, OSError, ValueError):
        return None
    raw = str(raw_obj)
    return frozenset(path for path in raw.split("\0") if path)


def _read_bounded_blob_content(
    repo: Repo,
    blob_sha: str,
    size: int,
    *,
    is_binary: bool,
) -> str | None:
    if not blob_sha or is_binary or size <= 0 or size > _MAX_CONTENT_SCAN_BYTES:
        return None
    try:
        raw_obj = route_git_method(repo, "cat_file", ("blob", blob_sha))
    except (GitCommandError, OSError, ValueError):
        return None
    return str(raw_obj)


class _BlobStream(Protocol):
    def read(self, size: int) -> bytes: ...


@runtime_checkable
class _BlobStore(Protocol):
    def stream(self, binsha: bytes) -> _BlobStream: ...


def _is_text_blob(repo: Repo, blob_sha: str) -> bool:
    store: object = repo.odb
    if not isinstance(store, _BlobStore):
        return False
    try:
        return b"\0" not in store.stream(bytes.fromhex(blob_sha)).read(_BINARY_SNIFF_BYTES)
    except (GitError, OSError, ValueError):
        return False


def _name_the_hiding_attribute(root_path: Path, entries: list[DiffEntry]) -> list[DiffEntry]:
    hidden = [entry.path for entry in entries if entry.hidden_by is not None]
    if not hidden:
        return entries
    try:
        listed = run_git(
            ("check-attr", "-z", "--stdin", "binary", "diff"),
            cwd=root_path,
            label="git-hiding-attribute",
            options=GitRunOptions(input_data=b"\0".join(os.fsencode(path) for path in hidden)),
        ).stdout.split("\0")
    except ValueError:
        return entries
    named: dict[str, str] = {}
    for path, binary, diff in zip(hidden, listed[2::6], listed[5::6], strict=False):
        if binary == "set":
            named[path] = "binary"
        elif diff == "unset":
            named[path] = "-diff"
        elif diff not in {"set", "unspecified"}:
            named[path] = f"diff={diff}"
    return [replace(entry, hidden_by=named.get(entry.path, entry.hidden_by)) for entry in entries]


def diff_tree(repo_root: Path | str, ref: str, base: str = "HEAD") -> list[DiffEntry]:
    root_path = Path(repo_root).resolve()
    with _open_repo(root_path) as repo:
        try:
            raw_obj = route_git_method(
                repo,
                "diff_tree",
                ("-r", "-z", "--no-commit-id", *EVERY_CHANGE_ARGS, base, ref),
            )
        except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
            raise ProposalSealError(
                f"Failed to run diff-tree between {base} and {ref}: {exc}"
            ) from exc

        raw = str(raw_obj)
        if not raw:
            return []

        binary_paths = _collect_binary_paths(repo, base, ref)
        base_tree_paths = _collect_base_tree_paths(repo, base)

        tokens = raw.split("\0")
        entries: list[DiffEntry] = []
        i = 0
        while i < len(tokens):
            meta = tokens[i].strip()
            if not meta:
                i += 1
                continue
            parts = meta.split()
            if len(parts) < _DIFF_TREE_MIN_FIELDS:
                i += 1
                continue
            old_mode = parts[0].lstrip(":")
            new_mode = parts[1]
            new_sha = parts[3]
            status_token = parts[4]
            status = status_token[0]

            if i + 1 >= len(tokens):
                break
            path = tokens[i + 1]
            if status in ("R", "C") and i + 2 < len(tokens):
                path = tokens[i + 2]
                i += 3
            else:
                i += 2

            size = 0
            is_binary = path in binary_paths
            if status != "D":
                try:
                    size_obj = route_git_method(repo, "cat_file", ("-s", new_sha))
                    size_str = str(size_obj).strip()
                    size = int(size_str)
                except (GitCommandError, OSError, ValueError):
                    size = 0

            hides_text = is_binary and size > 0 and _is_text_blob(repo, new_sha)
            entries.append(
                DiffEntry(
                    path=path,
                    status=status,
                    old_mode=old_mode,
                    new_mode=new_mode,
                    size=size,
                    is_binary=is_binary,
                    content=_read_bounded_blob_content(
                        repo, new_sha, size, is_binary=is_binary and not hides_text
                    ),
                    hidden_by="a git setting" if hides_text else None,
                    base_tree_paths=base_tree_paths,
                )
            )

        return _name_the_hiding_attribute(root_path, entries)


def preflight(repo_root: Path | str, ref: str) -> None:
    root_path = Path(repo_root).resolve()
    git_dir = root_path / ".git"
    if not git_dir.exists():
        raise ProposalPreflightError(f"Repository metadata missing or damaged at {git_dir}")

    try:
        with _open_repo(root_path) as repo:
            try:
                route_git_method(repo, "rev_parse", ("--verify", "HEAD"))
            except (GitCommandError, OSError) as exc:
                raise ProposalPreflightError(f"HEAD does not resolve: {exc}") from exc

            try:
                route_git_method(repo, "rev_parse", ("--verify", ref))
            except (GitCommandError, OSError) as exc:
                raise ProposalPreflightError(
                    f"Proposal ref {ref!r} does not resolve: {exc}"
                ) from exc
    except ProposalPreflightError:
        raise
    except (GitError, OSError, RuntimeError, ValueError) as exc:
        raise ProposalPreflightError(f"Repository access failed for {repo_root}: {exc}") from exc


def _proposal_ref_sort_key(ref_name: str) -> tuple[int, str]:
    parts = ref_name.rsplit("/", 1)
    if len(parts) == _REF_PARTITION_COUNT and parts[1].isdigit():
        return (int(parts[1]), ref_name)
    return (-1, ref_name)


def prune(
    repo_root: Path | str,
    run_id: str | None = None,
    keep_refs: Iterable[str] | None = None,
    max_retained: int | None = None,
) -> list[str]:
    root_path = Path(repo_root).resolve()
    with _open_repo(root_path) as repo:
        prefix = f"refs/ralph/proposals/{run_id}" if run_id is not None else "refs/ralph/proposals"
        raw_refs_obj = route_git_method(
            repo,
            "for_each_ref",
            (prefix, "--format=%(refname)"),
        )
        raw_refs = str(raw_refs_obj)
        matching_refs = [line.strip() for line in raw_refs.splitlines() if line.strip()]
        matching_refs.sort(key=_proposal_ref_sort_key, reverse=True)

        keep_set = set(keep_refs) if keep_refs is not None else set()

        pruned: list[str] = []
        retained_count = 0
        for ref_name in matching_refs:
            if ref_name in keep_set:
                continue
            if max_retained is not None and retained_count < max_retained:
                retained_count += 1
                continue
            route_git_method(repo, "update_ref", ("-d", ref_name))
            pruned.append(ref_name)

        return pruned


def _remove_proposal_added_files(root_path: Path, diff_entries: list[DiffEntry]) -> None:
    for entry in diff_entries:
        if entry.status not in _PROPOSAL_ADDED_STATUSES:
            continue
        rel_path = entry.path
        if rel_path.startswith(".agent/") or rel_path == ".agent":
            continue
        if rel_path.startswith(".git/") or rel_path == ".git":
            continue

        target_file = root_path / rel_path
        if target_file.is_file() or target_file.is_symlink():
            target_file.unlink()
            parent = target_file.parent
            while parent != root_path:
                if parent == root_path / ".agent" or parent == root_path / ".git":
                    break
                try:
                    parent.rmdir()
                    parent = parent.parent
                except OSError:
                    break


def _rollback_completion_ref(proposal_ref: str) -> str | None:
    if not proposal_ref.startswith(_PROPOSAL_REF_PREFIX):
        return None
    suffix = proposal_ref.removeprefix(_PROPOSAL_REF_PREFIX)
    return _ROLLBACK_COMPLETION_REF_PREFIX + suffix


def _require_resolved_ref(repo: Repo, ref: str, label: str) -> str:
    try:
        return _resolve_full_object_name(repo, ref)
    except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
        raise ProposalPreflightError(f"{label} ref {ref!r} does not resolve: {exc}") from exc


def _restorable_index_ref(repo: Repo, baseline_ref: str | None) -> str:
    if baseline_ref is None:
        return "HEAD"
    index_ref = _baseline_index_ref(baseline_ref)
    try:
        _resolve_full_object_name(repo, index_ref)
    except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
        logger.warning(
            "Baseline index ref {index_ref} does not resolve ({err}); the baseline was sealed "
            "by an older build. Restoring the worktree to {baseline} and the index to HEAD, so "
            "changes staged before the run are left unstaged.",
            index_ref=index_ref,
            err=exc,
            baseline=baseline_ref,
        )
        _require_resolved_ref(repo, "HEAD", "Baseline index fallback")
        return "HEAD"
    return index_ref


def baseline_is_restorable(repo_root: Path | str, baseline_ref: str) -> bool:
    with _open_repo(Path(repo_root).resolve()) as repo:
        try:
            _resolve_full_object_name(repo, baseline_ref)
            _resolve_full_object_name(repo, _baseline_index_ref(baseline_ref))
        except (GitCommandError, OSError, RuntimeError, ValueError):
            return False
    return True


def _restore_worktree_to_ref(repo: Repo, target_ref: str) -> None:
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_index_path = Path(tmp_dir) / "restore_index"
        try:
            with repo.git.custom_environment(GIT_INDEX_FILE=str(tmp_index_path)):
                route_git_method(repo, "read_tree", (target_ref,))
                route_git_method(repo, "read_tree", ("--reset", "-u", target_ref))
        except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
            raise ProposalSealError(f"Failed to restore worktree to {target_ref}: {exc}") from exc


def _changed_paths(repo: Repo, base: str, target: str) -> set[str]:
    listing = as_str(
        route_git_method(
            repo, "diff", ("--no-renames", "--name-only", "-z", *EVERY_CHANGE_ARGS, base, target)
        ),
        field=f"paths changed between {base} and {target}",
    )
    return {path for path in listing.split("\0") if path}


def _baseline_rebased_onto_head(repo: Repo, baseline_ref: str) -> str | None:
    head = _resolve_full_object_name(repo, "HEAD")
    parent = _resolve_full_object_name(repo, f"{baseline_ref}^")
    if parent == head:
        return None
    landed = _changed_paths(repo, parent, head)
    pre_run = sorted(_changed_paths(repo, parent, baseline_ref) - landed)
    with (
        tempfile.TemporaryDirectory() as tmp_dir,
        repo.git.custom_environment(GIT_INDEX_FILE=str(Path(tmp_dir) / "rebased_index")),
    ):
        route_git_method(repo, "read_tree", (head,))
        for path in pre_run:
            entry = as_str(
                route_git_method(repo, "ls_tree", (baseline_ref, "--", path)),
                field=f"baseline entry for {path}",
            ).strip()
            if entry:
                mode, _kind, rest = entry.split(" ", 2)
                sha = rest.split("\t", 1)[0]
                route_git_method(
                    repo, "update_index", ("--add", "--cacheinfo", f"{mode},{sha},{path}")
                )
            else:
                route_git_method(repo, "update_index", ("--force-remove", "--", path))
        tree = as_str(route_git_method(repo, "write_tree"), field="rebased baseline tree").strip()
    logger.info(
        "HEAD moved past the rollback baseline {}; restoring to HEAD plus the {} pre-run "
        "path(s) the landed commits did not change, so landed work is kept",
        baseline_ref,
        len(pre_run),
    )
    return tree


def rollback(
    repo_root: Path | str,
    ref: str,
    baseline_ref: str | None = None,
    step_hook: Callable[[str], None] | None = None,
) -> None:
    if step_hook is not None:
        step_hook("preflight")

    preflight(repo_root, ref)

    root_path = Path(repo_root).resolve()
    with _open_repo(root_path) as repo:
        proposal_sha = _require_resolved_ref(repo, ref, "Proposal")
        worktree_ref = baseline_ref if baseline_ref is not None else "HEAD"
        _require_resolved_ref(repo, worktree_ref, "Baseline")
        index_ref = _restorable_index_ref(repo, baseline_ref)
        if baseline_ref is not None:
            rebased = _baseline_rebased_onto_head(repo, baseline_ref)
            if rebased is not None:
                worktree_ref, index_ref = rebased, "HEAD"
        diff_entries = diff_tree(repo_root, ref=ref, base=worktree_ref)

        if step_hook is not None:
            step_hook("read_tree")

        _restore_worktree_to_ref(repo, worktree_ref)

        if step_hook is not None:
            step_hook("remove_added_files")

        _remove_proposal_added_files(root_path, diff_entries)

        try:
            route_git_method(repo, "read_tree", ("--reset", index_ref))
        except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
            raise ProposalSealError(f"Failed to restore index to {index_ref}: {exc}") from exc

        completion_ref = _rollback_completion_ref(ref)
        if completion_ref is not None:
            try:
                route_git_method(repo, "update_ref", (completion_ref, proposal_sha))
            except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
                raise ProposalSealError(
                    f"Failed to persist rollback completion {completion_ref!r}: {exc}"
                ) from exc

        if step_hook is not None:
            step_hook("complete")

        _mark_rejected_proposal(root_path, ref)


REJECTED_PROPOSAL_REF_PREFIX = "refs/ralph/rejected-proposals/"

_FULL_OBJECT_NAME_RE: re.Pattern[str] = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")


def _resolve_full_object_name(repo: Repo, ref: str) -> str:
    resolved = as_str(
        route_git_method(repo, "rev_parse", ("--verify", ref)),
        field=f"resolved object name for {ref!r}",
    ).strip()
    if _FULL_OBJECT_NAME_RE.fullmatch(resolved) is None:
        raise ValueError(f"Ref {ref!r} did not resolve to a full object name")
    return resolved


def rollback_completed(repo_root: Path | str, proposal_ref: str) -> bool:
    completion_ref = _rollback_completion_ref(proposal_ref)
    if completion_ref is None:
        return False
    root_path = Path(repo_root).resolve()
    with _open_repo(root_path) as repo:
        proposal_sha = _require_resolved_ref(repo, proposal_ref, "Proposal")
        try:
            completion_sha = _resolve_full_object_name(repo, completion_ref)
        except (GitCommandError, OSError, RuntimeError, ValueError):
            return False
        return proposal_sha == completion_sha


def _mark_rejected_proposal(repo_root: Path, proposal_ref: str) -> None:
    if not proposal_ref.startswith(_PROPOSAL_REF_PREFIX):
        return
    marker_ref = REJECTED_PROPOSAL_REF_PREFIX + proposal_ref[len(_PROPOSAL_REF_PREFIX) :]
    try:
        with _open_repo(repo_root) as repo:
            sha = _resolve_full_object_name(repo, proposal_ref)
            route_git_method(repo, "update_ref", (marker_ref, sha))
    except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
        logger.warning(
            "Could not mark the rejected proposal ref {ref}: {err}",
            ref=proposal_ref,
            err=exc,
        )


__all__ = [
    "REJECTED_PROPOSAL_REF_PREFIX",
    "DiffEntry",
    "ProposalPreflightError",
    "ProposalSealError",
    "Seal",
    "diff_tree",
    "preflight",
    "prune",
    "rollback",
    "rollback_completed",
    "seal_baseline",
    "seal_pending",
]
