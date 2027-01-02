from __future__ import annotations

import json
import re
import shlex
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.git_file_list import without_entries_behind_links
from ralph.git.hardening import COMMIT_PIN_CONFIG_ARGS
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_bytes_if_changed

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

__all__ = [
    "KEPT_FOR",
    "KEPT_VERSIONS_PREFIX",
    "build_tree",
    "commit_tree",
    "keep_versions",
    "remove_kept_version",
    "remove_old_versions",
    "store_files",
]

KEPT_VERSIONS_PREFIX: Final = "refs/ralph-kept/"
KEPT_FOR: Final = timedelta(days=90)
_DATED: Final = re.compile(r"(\d{4}-\d\d-\d\d)_([0-9a-f]{40,64})")
_PAUSED: Final = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")
_GITLINK: Final = "160000"
_MISSING_WORKTREES: Final = "ralph-missing-worktrees"
_STORED_AT_ONCE: Final = 500
_IDENTITY: Final = {
    "GIT_AUTHOR_NAME": "Ralph Workflow",
    "GIT_AUTHOR_EMAIL": "noreply@ralphworkflow.com",
    "GIT_COMMITTER_NAME": "Ralph Workflow",
    "GIT_COMMITTER_EMAIL": "noreply@ralphworkflow.com",
}


def store_files(root: Path, paths: Sequence[str]) -> dict[str, str]:
    stored: dict[str, str] = {}
    for names in batched(paths, _STORED_AT_ONCE):
        reached = {*without_entries_behind_links(root, names)}
        if links := [name for name in names if name not in reached or (root / name).is_symlink()]:
            raise RuntimeError(f"a link leads to {', '.join(links)}, so it is not read")
        oids = _answer(root, ("hash-object", "-w", "--no-filters", "--", *names)).split()
        stored.update(zip(names, oids, strict=True))
    return stored


def keep_versions(
    root: Path,
    name: str,
    parts: Mapping[str, Mapping[str, tuple[str, str]]],
    *,
    message: str = "",
    parents: Sequence[str] = (),
    today: date | None = None,
) -> str:
    entries = [
        (f"{part}/{path}", mode, "commit" if mode == _GITLINK else "blob", oid)
        for part, versions in parts.items()
        for path, (mode, oid) in versions.items()
    ]
    text = f"ralph kept versions: {name}\n\n{message}\n"
    commit = commit_tree(root, build_tree(root, entries), parents, message=text)
    day = today or datetime.now(UTC).date()
    ref = f"{KEPT_VERSIONS_PREFIX}{name}/{day.isoformat()}_{commit}"
    _answer(root, ("update-ref", "--no-deref", ref, commit))
    listed = _answer(root, ("ls-tree", "-r", "-z", "--full-tree", ref))
    expected = {f"{mode} {kind} {oid}\t{path}" for path, mode, kind, oid in entries}
    if {line for line in listed.split("\0") if line} != expected:
        raise RuntimeError(f"{ref} does not hold every version it should keep")
    return ref


def remove_kept_version(root: Path, ref: str) -> None:
    _answer(root, ("update-ref", "--no-deref", "-d", ref))


def remove_old_versions(
    root: Path, record_of: Callable[[Path], Path], *, today: date | None = None
) -> None:
    first_kept = (today or datetime.now(UTC).date()) - KEPT_FOR
    try:
        listed = _answer(
            root, ("for-each-ref", "--format=%(refname) %(symref)", KEPT_VERSIONS_PREFIX)
        )
        kept = [line.partition(" ") for line in listed.splitlines()]
        for ref, _space, points_to in kept:
            if points_to:
                logger.warning(
                    "{} is no version that Ralph kept, because it only points to {}, so it stays. "
                    "`git symbolic-ref -d {}` removes it and leaves {} alone",
                    ref,
                    points_to,
                    ref,
                    points_to,
                )
        old = [ref for ref, _space, to in kept if not to and _was_kept_before(first_kept, ref)]
        if not old:
            return
        shared = root / _answer(root, ("rev-parse", "--git-common-dir")).removesuffix("\n")
        folders = _worktrees(root)
        missing = [folder for folder in folders if not folder.exists()]
        _tell_missing_worktrees(root, shared, missing)
        if missing:
            return
        records = _open_records(root, shared, folders, record_of)
        unused = [ref for ref in old if ref.rpartition("_")[2] not in records]
        for ref in unused:
            commit = _answer(root, ("rev-parse", "--verify", ref)).removesuffix("\n")
            _answer(root, ("update-ref", "--no-deref", "-d", ref, commit))
            logger.info(
                "removed the old kept version {}; until git cleans up, "
                "`git -C {} update-ref {} {}` brings it back",
                ref,
                shlex.quote(str(root)),
                ref,
                commit,
            )
    except GIT_CALL_FAILURES as exc:
        logger.warning("old kept versions of {} stay for now: {}", root, exc)
        return
    if unused:
        logger.info(
            "{} kept version(s) older than {} days were removed from {}",
            len(unused),
            KEPT_FOR.days,
            KEPT_VERSIONS_PREFIX,
        )


def _was_kept_before(day: date, ref: str) -> bool:
    dated = _DATED.fullmatch(ref.rpartition("/")[2])
    try:
        return dated is not None and date.fromisoformat(dated[1]) < day
    except ValueError:
        return False


def _worktrees(root: Path) -> list[Path]:
    listed = _answer(root, ("worktree", "list", "--porcelain", "-z"))
    return [
        Path(line.removeprefix("worktree "))
        for line in listed.split("\0")
        if line.startswith("worktree ")
    ]


def _tell_missing_worktrees(root: Path, shared: Path, missing: list[Path]) -> None:
    told = shared / _MISSING_WORKTREES
    if not missing:
        told.unlink(missing_ok=True)
        return
    names = "\0".join(map(str, missing)).encode("utf-8", errors="surrogateescape")
    if told.exists() and told.read_bytes() == names:
        return
    for folder in missing:
        logger.warning(
            "the worktree {} is not there, so no old kept version of {} is removed. If the folder is "
            "only away for now, for example on a disk that is not mounted, do nothing. Only if it was "
            "deleted for good, run `git -C {} worktree remove {}`: it removes this one entry, and "
            "with it what was staged there and a paused rebase. This is said once",
            folder,
            root,
            shlex.quote(str(root)),
            shlex.quote(str(folder)),
        )
    write_bytes_if_changed(DEFAULT_FILE_BACKEND, told, names)


def _open_records(
    root: Path, shared: Path, folders: list[Path], record_of: Callable[[Path], Path]
) -> str:
    for git_dir in (shared, *(shared / "worktrees").glob("*")):
        for marker in _PAUSED:
            if (git_dir / marker).exists():
                raise RuntimeError(f"an operation is not finished, see {git_dir / marker}")
    project = _answer(root, ("rev-parse", "--show-prefix")).removesuffix("\n")
    records = {record_of(place) for folder in folders for place in (folder, folder / project)}
    return "\n".join(_text_of(record) for record in sorted(records))


def _text_of(record: Path) -> str:
    try:
        text = record.read_text(encoding="utf-8")
        parsed: object = json.loads(text)
        if not isinstance(parsed, dict):
            raise _unreadable(record, "it is damaged")
    except (FileNotFoundError, NotADirectoryError) as exc:
        for place in (record, *record.parents):
            if place.is_symlink() and not place.exists():
                raise _unreadable(record, f"the link {place} leads nowhere") from exc
        return ""
    except OSError as exc:
        raise _unreadable(record, exc.strerror or type(exc).__name__) from exc
    except (ValueError, RecursionError) as exc:
        raise _unreadable(record, "it is damaged") from exc
    return text


def _unreadable(record: Path, reason: str) -> RuntimeError:
    return RuntimeError(
        f"the record of a landing, {record}, cannot be read ({reason}), and it may still name one "
        "of them. Make it readable, or move it away if no landing is open there; the next start "
        "then removes them"
    )


def build_tree(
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
            subtree = build_tree(root, items)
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
        raise RuntimeError(f"snapshot tree could not be written: {stderr}")
    return tree


def commit_tree(root: Path, tree: str, parents: Sequence[str], *, message: str) -> str:
    args = [*COMMIT_PIN_CONFIG_ARGS, "commit-tree", tree]
    for parent in parents:
        args.extend(("-p", parent))
    result = run_git(
        args,
        cwd=root,
        label="auto-integrate:stale-snapshot-commit",
        options=GitRunOptions(
            env=_IDENTITY,
            input_data=message,
        ),
    )
    commit = result.stdout.strip()
    if result.returncode != 0 or not commit:
        stderr = (result.stderr or result.stdout).strip()[:200]
        raise RuntimeError(f"snapshot commit could not be created: {stderr}")
    return commit


def _answer(root: Path, args: tuple[str, ...]) -> str:
    options = GitRunOptions(text=False, undecodable="surrogateescape")
    answer = run_git(args, cwd=root, label="git-kept-versions", options=options)
    if answer.returncode != 0:
        raise RuntimeError(f"`git {args[0]}` failed: {answer.stderr.strip()[:200]}")
    return answer.stdout
