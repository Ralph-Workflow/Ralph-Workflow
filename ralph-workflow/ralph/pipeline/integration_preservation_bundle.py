from __future__ import annotations

import hashlib
import re
import shlex
import shutil
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from loguru import logger

from ralph.git._diff_options import APPLICABLE_PATCH_ARGS, APPLY_PATCH_ARGS, EVERY_CHANGE_ARGS
from ralph.git._own_repository import folder_with_git, not_the_own_repository
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND

__all__ = [
    "PRESERVATION_BUNDLE_RETENTION_SECONDS",
    "IntegrationPreservationBundle",
    "carry_preserved_commits",
    "preserve_integration_state",
    "prune_expired_preservation_bundles",
    "reapply_preserved_progress",
]

PRESERVATION_BUNDLE_RETENTION_SECONDS: Final[float] = 24 * 60 * 60
_SHOWN_FILES: Final = 10
_NO_SUCH_REVISION: Final = 1
_NOT_COUNTED: Final = "-"
_WILDCARD: Final = re.compile(r"[*?\[\\]")
_AS_IT_IS: Final = r"\\\g<0>"


class _NoAnswerError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class IntegrationPreservationBundle:
    manifest_path: str
    backup_refs: tuple[str, ...]
    worktree_archive: str
    index_copy: str | None
    work_diff: str
    resolution_copy: str | None
    carried_commits: tuple[str, ...]
    carry_failures: tuple[str, ...]
    intent_record: str


def _answer(root: Path, args: tuple[str, ...], label: str) -> str:
    result = run_git(args, cwd=root, label=label)
    if result.returncode != 0:
        raise _NoAnswerError(f"git {args[0]}: {result.stderr.strip() or 'no reason given'}")
    return result.stdout


def _index_of(root: Path, label: str) -> Path:
    args = ("rev-parse", "--path-format=absolute", "--git-path", "index")
    return Path(_answer(root, args, label).removesuffix("\n"))


def _resolutions_of(root: Path, label: str) -> Path:
    git_dir = _answer(root, ("rev-parse", "--absolute-git-dir"), label)
    return Path(git_dir.removesuffix("\n")) / "rr-cache"


def _worktree_content(root: Path) -> tuple[str, ...]:
    listed = _answer(
        root,
        ("ls-files", "-z", "--cached", "--others", "--exclude-standard"),
        label="integration-preservation:list-content",
    )
    names: list[str] = []
    seen: set[str] = set()
    for name in listed.split("\0"):
        if not name or name in seen or name in {".git", ".agent"}:
            continue
        if name.startswith((".git/", ".agent/")):
            continue
        seen.add(name)
        names.append(name)
    return tuple(names)


def prune_expired_preservation_bundles(
    state_dir: Path, *, now: float | None = None
) -> tuple[Path, ...]:
    bundles_root = state_dir / "integration-preservation"
    try:
        children = tuple(bundles_root.iterdir())
    except OSError:
        return ()
    cutoff = (time.time() if now is None else now) - PRESERVATION_BUNDLE_RETENTION_SECONDS
    removed: list[Path] = []
    for child in children:
        try:
            expired = child.is_dir() and child.stat().st_mtime < cutoff
        except OSError:
            continue
        if not expired:
            continue
        shutil.rmtree(child, ignore_errors=True)
        if not child.exists():
            removed.append(child)
    if removed:
        logger.info(
            "integration preservation: removed {} bundle(s) older than {}h from {}",
            len(removed),
            int(PRESERVATION_BUNDLE_RETENTION_SECONDS // 3600),
            bundles_root,
        )
    return tuple(removed)


def _has_no_repository(root: Path) -> bool:
    if folder_with_git(root) is None:
        return True
    return not DEFAULT_FILE_BACKEND.exists(root / ".git") and _belongs_to_another_repository(root)


def _belongs_to_another_repository(root: Path) -> bool:
    unusable = (
        DEFAULT_FILE_BACKEND.exists(root / ".git") and folder_with_git(root) != root.resolve()
    )
    try:
        return unusable or bool(not_the_own_repository(root))
    except OSError as exc:
        logger.warning("Nobody can tell which repository {} belongs to: {}", root, exc)
        return True


def _back_up_tips(root: Path, token: str) -> tuple[str, ...]:
    tips: dict[str, str] = {}
    listed = _answer(
        root,
        ("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads/"),
        label="integration-preservation:list-tips",
    )
    for row in listed.splitlines():
        ref, _, sha = row.partition(" ")
        tips[ref.removeprefix("refs/heads/").replace("/", "-")] = sha
    for name in ("HEAD", "ORIG_HEAD", "REBASE_HEAD", "MERGE_HEAD"):
        args = ("rev-parse", "--verify", "--quiet", name)
        tip = run_git(args, cwd=root, label="integration-preservation:read-operation-tip")
        if tip.returncode not in {0, _NO_SUCH_REVISION}:
            raise _NoAnswerError(f"git rev-parse {name}: {tip.stderr.strip()}")
        if tip.returncode == 0:
            tips[name.lower()] = tip.stdout.strip()
    backups = {f"refs/ralph-preserved/{token}/tips/{name}": sha for name, sha in tips.items()}
    for backup, sha in backups.items():
        _answer(root, ("update-ref", backup, sha), label="integration-preservation:backup-tip")
    return tuple(backups)


def _changed_lines(numstat: str) -> dict[str, tuple[int, int] | None]:
    changed: dict[str, tuple[int, int] | None] = {}
    for row in numstat.split("\0"):
        if row:
            added, removed, name = row.split("\t", 2)
            before = changed.get(name, (0, 0))
            if before is None or added == _NOT_COUNTED:
                changed[name] = None
            else:
                changed[name] = (before[0] + int(added), before[1] + int(removed))
    return changed


def _holds_all(saved: dict[str, tuple[int, int] | None], now: str) -> bool:
    expected = _changed_lines(now)
    return saved.keys() == expected.keys() and all(
        None in {lines, expected[name]} or lines == expected[name] for name, lines in saved.items()
    )


def _only(option: str, name: str) -> str:
    return f"--{option}={_WILDCARD.sub(_AS_IT_IS, name)}"


def _is_in_place(top: Path, diff_path: Path, *only: str) -> bool:
    return (
        run_git(
            ("apply", "--check", "--reverse", *only, *APPLY_PATCH_ARGS, str(diff_path.resolve())),
            cwd=top,
            label="integration-preservation:is-in-place",
        ).returncode
        == 0
    )


def _save_work_diff(root: Path, diff_path: Path) -> None:
    top = _top_folder(root)
    if top is None:
        raise _NoAnswerError("git did not say to which repository the folder belongs")
    _answer(
        root,
        ("diff", *APPLICABLE_PATCH_ARGS, f"--output={diff_path.resolve()}", "HEAD"),
        label="integration-preservation:work-diff",
    )
    now = _answer(
        root,
        ("diff", *EVERY_CHANGE_ARGS, "--no-renames", "--numstat", "-z", "HEAD"),
        label="integration-preservation:changed-lines",
    )
    saved = _saved_lines(top, diff_path)
    if not _holds_all(saved, now) or (saved and not _is_in_place(top, diff_path)):
        raise _NoAnswerError(f"{diff_path} does not hold all of them")


def _saved_lines(top: Path, diff_path: Path) -> dict[str, tuple[int, int] | None]:
    if DEFAULT_FILE_BACKEND.read_bytes(diff_path) == b"":
        return {}
    args = ("apply", "--numstat", "-z", *APPLY_PATCH_ARGS, str(diff_path.resolve()))
    return _changed_lines(_answer(top, args, label="integration-preservation:list-work-diff"))


def _carryable_commits(root: Path, target: str) -> tuple[tuple[str, ...], str, tuple[str, ...]]:
    added = f"{target}..HEAD"
    try:
        commits = _answer(
            root,
            ("rev-list", "--reverse", added),
            label="integration-preservation:carryable-commits",
        ).split()
        intent = _answer(
            root, ("log", "--format=%H%n%B%n---", added), label="integration-preservation:intent"
        )
    except _NoAnswerError as exc:
        return (), "", (f"commit range could not be read ({exc})",)
    return tuple(commits), intent, ()


def preserve_integration_state(
    root: Path,
    *,
    state_dir: Path,
    target: str,
) -> IntegrationPreservationBundle | None:
    prune_expired_preservation_bundles(state_dir)
    token_source = f"{root.resolve()}:{time.time_ns()}".encode()
    token = hashlib.sha256(token_source).hexdigest()[:16]
    bundle_dir = state_dir / "integration-preservation" / token
    archive_path = bundle_dir / "worktree.tar"
    diff_path = bundle_dir / "work.diff"
    names: tuple[str, ...] = ()
    backup_refs: tuple[str, ...] = ()
    commits: tuple[str, ...] = ()
    intent = ""
    carry_failures: tuple[str, ...] = ()
    copied_index: str | None = None
    resolution_copy: str | None = None
    try:
        bundle_dir.mkdir(parents=True, exist_ok=False)
        if _has_no_repository(root):
            logger.warning(
                "integration preservation: {} has no .git, so nobody can tell whether it holds "
                "uncommitted changes; none are saved",
                root,
            )
            diff_path.write_text("", encoding="utf-8")
        else:
            backup_refs = _back_up_tips(root, token)
            names = _worktree_content(root)
            index_source = _index_of(root, label="integration-preservation:index-path")
            if index_source.is_file():
                copied_index = str(shutil.copy2(index_source, bundle_dir / "index"))
            _save_work_diff(root, diff_path)
            rr_cache = _resolutions_of(root, label="integration-preservation:git-dir")
            if rr_cache.is_dir():
                resolution_copy = str(
                    shutil.copytree(rr_cache, bundle_dir / "recorded-resolutions")
                )
            commits, intent, carry_failures = _carryable_commits(root, target)
        with tarfile.open(archive_path, "w") as archive:
            for relative in names:
                path = root / relative
                if path.is_file() or path.is_symlink():
                    archive.add(path, arcname=relative, recursive=False)
        intent_path = bundle_dir / "intent.txt"
        intent_path.write_text(intent, encoding="utf-8")
        manifest_path = bundle_dir / "manifest.json"
        bundle = IntegrationPreservationBundle(
            manifest_path=str(manifest_path),
            backup_refs=backup_refs,
            worktree_archive=str(archive_path),
            index_copy=copied_index,
            work_diff=str(diff_path),
            resolution_copy=resolution_copy,
            carried_commits=commits,
            carry_failures=carry_failures,
            intent_record=str(intent_path),
        )
        manifest_path.write_text(
            "\n".join(
                (
                    f"worktree_archive={bundle.worktree_archive}",
                    f"index_copy={bundle.index_copy or ''}",
                    f"work_diff={bundle.work_diff}",
                    f"resolution_copy={bundle.resolution_copy or ''}",
                    f"intent_record={bundle.intent_record}",
                    *(f"backup_ref={ref}" for ref in bundle.backup_refs),
                    *(f"carryable_commit={commit}" for commit in bundle.carried_commits),
                    *(f"not_carried={failure}" for failure in bundle.carry_failures),
                )
            )
            + "\n",
            encoding="utf-8",
        )
        return bundle
    except (OSError, tarfile.TarError, _NoAnswerError) as exc:
        logger.error(
            "integration preservation: the uncommitted changes of {} could not be saved ({}), so "
            "nothing is reset",
            root,
            exc,
        )
        return None


def carry_preserved_commits(
    root: Path,
    bundle: IntegrationPreservationBundle,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    carried: list[str] = []
    failures: list[str] = list(bundle.carry_failures)
    for commit in bundle.carried_commits:
        result = run_git(
            ("-c", "core.hooksPath=/dev/null", "cherry-pick", commit),
            cwd=root,
            label="integration-preservation:carry-commit",
        )
        if result.returncode == 0:
            carried.append(commit)
            continue
        run_git(
            ("-c", "core.hooksPath=/dev/null", "cherry-pick", "--abort"),
            cwd=root,
            label="integration-preservation:abort-carry",
        )
        failures.append(f"{commit}: did not replay cleanly")
    return tuple(carried), tuple(failures)


def _top_folder(root: Path) -> Path | None:
    top = run_git(
        ("rev-parse", "--show-toplevel"), cwd=root, label="integration-preservation:top-folder"
    )
    if top.returncode != 0 or _belongs_to_another_repository(root):
        return None
    return Path(top.stdout.removesuffix("\n"))


def _archived_names(bundle: IntegrationPreservationBundle) -> frozenset[str]:
    try:
        with tarfile.open(name=bundle.worktree_archive, mode="r") as archive:
            return frozenset(archive.getnames())
    except (OSError, tarfile.TarError):
        return frozenset()


def _where_the_changes_are(
    root: Path, top: Path | None, bundle: IntegrationPreservationBundle
) -> str:
    command = shlex.join(("git", "apply", *APPLY_PATCH_ARGS, bundle.work_diff))
    one_file = shlex.join(("tar", "-xf", bundle.worktree_archive, "-C", str(root)))
    return (
        f"The changes are in {bundle.work_diff}; to put them back, run in "
        f"{top or 'the top folder of the repository'}: {command}. If they do not fit, {one_file} "
        f"<file> overwrites one file with its complete copy. {_which_files(root, top, bundle)} "
        f"Both are kept for {int(PRESERVATION_BUNDLE_RETENTION_SECONDS // 3600)} hours"
    )


def _which_files(root: Path, top: Path | None, bundle: IntegrationPreservationBundle) -> str:
    if top is None:
        return "Which files they concern is not known."
    try:
        changed = _saved_lines(top, Path(bundle.work_diff))
    except (OSError, _NoAnswerError) as exc:
        return f"Which files they concern could not be listed ({exc})."
    here = root.resolve().relative_to(top.resolve()).as_posix()
    archived = {name if here == "." else f"{here}/{name}": name for name in _archived_names(bundle)}
    complete = [archived[name] for name in changed if name in archived]
    without = [name for name in changed if name not in archived]
    return (
        f"Complete copies in {bundle.worktree_archive} ({len(complete)}): "
        f"{', '.join(complete[:_SHOWN_FILES]) or 'none'}. Not in it, for example because they were "
        f"deleted ({len(without)}): {', '.join(without[:_SHOWN_FILES]) or 'none'}."
    )


def _put_back(top: Path | None, diff_path: Path) -> bool:
    if top is None:
        raise _NoAnswerError("git did not say to which repository the folder belongs")
    args = ("apply", *APPLY_PATCH_ARGS, str(diff_path.resolve()))
    if run_git(args, cwd=top, label="integration-preservation:reapply-work-diff").returncode != 0:
        there = [
            _only("exclude", name)
            for name in _saved_lines(top, diff_path)
            if _is_in_place(top, diff_path, _only("include", name))
        ]
        _answer(
            top, (*args[:1], *there, *args[1:]), label="integration-preservation:reapply-work-diff"
        )
    return _is_in_place(top, diff_path)


def _reapply_work_diff(root: Path, bundle: IntegrationPreservationBundle) -> bool:
    diff_path = Path(bundle.work_diff)
    if DEFAULT_FILE_BACKEND.exists(diff_path) and DEFAULT_FILE_BACKEND.read_bytes(diff_path) == b"":
        return True
    top = _top_folder(root)
    try:
        if _put_back(top, diff_path):
            return True
        reason = "it is not certain that all of them are back"
    except (OSError, _NoAnswerError) as exc:
        reason = str(exc)
    logger.error(
        "integration preservation: uncommitted changes are missing from {}, or nobody can confirm "
        "that they are back ({}). {}",
        root,
        reason,
        _where_the_changes_are(root, top, bundle),
    )
    return False


def reapply_preserved_progress(
    root: Path,
    bundle: IntegrationPreservationBundle,
) -> bool:
    if bundle.index_copy is not None:
        try:
            shutil.copy2(
                bundle.index_copy,
                _index_of(root, label="integration-preservation:reapply-index-path"),
            )
        except (OSError, _NoAnswerError) as exc:
            logger.error(
                "integration preservation: what was staged in {} could not be put back ({}). It is "
                "saved in {}",
                root,
                exc,
                bundle.index_copy,
            )
    changes_back = _reapply_work_diff(root, bundle)
    if bundle.resolution_copy is not None:
        try:
            destination = _resolutions_of(root, label="integration-preservation:reapply-git-dir")
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(bundle.resolution_copy, destination)
        except (OSError, _NoAnswerError) as exc:
            logger.error(
                "integration preservation: the recorded conflict resolutions could not be put back "
                "in {} ({}). They are saved in {}",
                root,
                exc,
                bundle.resolution_copy,
            )
    return changes_back
