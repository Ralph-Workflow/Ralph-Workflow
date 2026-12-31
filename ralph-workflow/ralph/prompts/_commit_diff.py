from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.executor.process import ProcessRunOptions, run_process
from ralph.git._diff_options import (
    EVERY_CHANGE_ARGS,
    EVERY_CHANGE_PATCH_ARGS,
    EVERY_STATUS_ARGS,
)
from ralph.git.agent_state import WITHOUT_AGENT_STATE
from ralph.git.run_start_files import hidden_new_files, untracked_status_args
from ralph.git.secret_content import RECOGNIZED_SECRET_NAMES, is_recognized_secret_path

if TYPE_CHECKING:
    from pathlib import Path
from ralph.prompts.payload_refs import sanitize_surrogates as _sanitize_surrogates


def _is_inside_git_repo(workspace_root: Path) -> bool:
    path = workspace_root.resolve()
    for _ in range(100):
        if (path / ".git").exists():
            return True
        parent = path.parent
        if parent == path:
            return False
        path = parent
    return False


_MAX_UNTRACKED_FILES_IN_DIFF: int = 500

_UNTRACKED_HEADER: str = "## Untracked files (not yet tracked by git):"

_UNTRACKED_FOOTER_TEMPLATE: str = (
    "... and {remaining} more untracked files not shown (see git status)"
)

_NO_DIFF_SENTINEL: str = "(no diff available)"
_WITHHELD_HEADER: Final[str] = (
    "## Files whose content is withheld\n"
    "What is in these files is not shown, because they are or could be secrets. Do not open or "
    "quote a secret. Normally such a file is not committed."
)
_UNNAMED_WITHHELD_FILES: Final[str] = (
    "## Recognized secret changes\n"
    "[redacted: the content of files that are or could be secrets is not shown]"
)
_MAX_WITHHELD_FILES_SHOWN: Final[int] = 100
_EVERY_FILE: Final[str] = ":(top,exclude,glob)**"
_NAMES_PER_CALL: Final[int] = 400
_CHANGE_KINDS: Final[dict[str, str]] = {"A": "new", "D": "deleted"}
_WITHOUT_SECRET_NAMES: Final[tuple[str, ...]] = tuple(
    f":(top,exclude,glob)**/{name}" for name in RECOGNIZED_SECRET_NAMES
)


def _git_output_or_empty(workspace_root: Path, *args: str) -> str:
    result = run_process(
        "git",
        args,
        options=ProcessRunOptions(cwd=workspace_root),
    )
    if result.returncode != 0:
        return ""
    return _sanitize_surrogates(result.stdout).strip()


def _format_untracked_section(untracked_paths: list[str]) -> str:
    if not untracked_paths:
        return ""
    total = len(untracked_paths)
    if total <= _MAX_UNTRACKED_FILES_IN_DIFF:
        body = "\n".join(untracked_paths)
        return f"{_UNTRACKED_HEADER}\n{body}"
    visible = untracked_paths[:_MAX_UNTRACKED_FILES_IN_DIFF]
    remaining = total - _MAX_UNTRACKED_FILES_IN_DIFF
    footer = _UNTRACKED_FOOTER_TEMPLATE.format(remaining=remaining)
    return f"{_UNTRACKED_HEADER}\n" + "\n".join(visible) + f"\n{footer}"


def _combine_tracked_and_untracked(tracked: str, untracked_raw: str) -> str:
    untracked_paths = [line for line in untracked_raw.splitlines() if line.strip()]
    untracked_section = _format_untracked_section(untracked_paths)
    if not tracked:
        return untracked_section
    if not untracked_section:
        return tracked
    return f"{tracked}\n\n{untracked_section}"


def _untracked_paths_if_nothing_else_changed(
    workspace_root: Path, created: tuple[str, ...] | None
) -> list[str]:
    status = _git_output_or_empty(
        workspace_root,
        "status",
        "--porcelain=v1",
        "-z",
        *EVERY_STATUS_ARGS,
        *untracked_status_args(created),
        *WITHOUT_AGENT_STATE,
    )
    entries = [entry for entry in status.split("\0") if entry]
    if any(not entry.startswith("?? ") for entry in entries):
        return []
    return [entry[3:] for entry in entries]


def _shown_path(path: str) -> str:
    return json.dumps(path, ensure_ascii=False)


class _Change(NamedTuple):
    status: str
    source: str
    path: str
    blobs: frozenset[str]


def _changed_names(workspace_root: Path, *args: str) -> list[_Change] | None:
    result = run_process(
        "git",
        ("diff", "--raw", "--no-abbrev", "-z", *EVERY_CHANGE_ARGS, *args),
        options=ProcessRunOptions(cwd=workspace_root),
    )
    if result.returncode != 0:
        return None
    fields = iter(_sanitize_surrogates(result.stdout).split("\0"))
    changes: list[_Change] = []
    for record in fields:
        source = path = next(fields, "")
        if not path:
            continue
        *_, before, after, status = record.split(" ")
        if status.startswith(("R", "C")):
            path = next(fields, "")
        blobs = frozenset(blob for blob in (before, after) if blob.strip("0"))
        changes.append(_Change(status[:1], source, path, blobs))
    return changes


def _tracked_secret_blobs(workspace_root: Path, revision: str) -> dict[str, str] | None:
    if revision == "--cached":
        return {}
    listed = run_process(
        "git",
        ("ls-tree", "-r", "-z", "--full-tree", revision),
        options=ProcessRunOptions(cwd=workspace_root),
    )
    if listed.returncode != 0:
        return None
    listing = _sanitize_surrogates(listed.stdout)
    entries = (entry.partition("\t") for entry in listing.split("\0") if entry)
    return {
        details.split(" ")[-1]: path
        for details, _, path in entries
        if is_recognized_secret_path(path)
    }


def _copies_of_a_secret(
    workspace_root: Path, revision: str, changes: list[_Change]
) -> dict[str, str] | None:
    if not changes:
        return {}
    secret_blobs = _tracked_secret_blobs(workspace_root, revision)
    if secret_blobs is None:
        return None
    for change in changes:
        if is_recognized_secret_path(change.path):
            secret_blobs.update(dict.fromkeys(change.blobs, change.path))
    if not secret_blobs:
        return {}
    secret_blobs.pop(_git_output_or_empty(workspace_root, "hash-object", os.devnull), None)
    return {
        change.path: secret_blobs[blob]
        for change in changes
        if not is_recognized_secret_path(change.path)
        for blob in change.blobs & secret_blobs.keys()
    }


def _files_like_a_secret(
    workspace_root: Path, secrets: list[str], candidates: list[str], *compared: str
) -> dict[str, str]:
    if not secrets:
        return {}
    found: dict[str, str] = {}
    for start in range(0, len(candidates), _NAMES_PER_CALL):
        batch = candidates[start : start + _NAMES_PER_CALL]
        changes = _changed_names(
            workspace_root,
            "--find-copies",
            "-l0",
            *compared,
            "--",
            *(f":(top,literal){path}" for path in [*secrets, *batch]),
        )
        if changes is None:
            found.update((path, secrets[0]) for path in batch)
            continue
        found.update(
            (change.path, change.source)
            for change in changes
            if change.path != change.source and not is_recognized_secret_path(change.path)
        )
    return found


def _not_compared(changes: list[_Change]) -> str:
    named = [
        f"{_shown_path(change.path)} ({_CHANGE_KINDS.get(change.status, 'changed')})"
        for change in changes[:_MAX_WITHHELD_FILES_SHOWN]
    ]
    more = len(changes) - len(named)
    return (
        "- content not shown, because Ralph could not compare it with the secret files of the "
        f"commit: {', '.join(named)}" + (f" and {more} more" if more else "")
    )


def _withheld_changes(workspace_root: Path, *revisions: str) -> tuple[list[str], list[str]]:
    changes = _changed_names(workspace_root, "--no-renames", *revisions, "--")
    if changes is None:
        return ["- no content shown, because Ralph could not list the changed files"], [_EVERY_FILE]
    alike = _copies_of_a_secret(workspace_root, revisions[0], changes)
    if alike is None:
        return [_not_compared(changes)], [_EVERY_FILE]
    secrets = [change for change in changes if is_recognized_secret_path(change.path)]
    others = [
        change
        for change in changes
        if change.path not in alike and not is_recognized_secret_path(change.path)
    ]
    for kind, compared in (("A", revisions), ("D", ("-R", *revisions))):
        alike |= _files_like_a_secret(
            workspace_root,
            [change.path for change in secrets if change.status != kind],
            [change.path for change in others if change.status == kind],
            *compared,
        )
    lines = [
        f"- {_shown_path(change.path)} ({_CHANGE_KINDS.get(change.status, 'changed')})"
        for change in secrets
    ]
    lines += [
        f"- {_shown_path(change.path)} ({_CHANGE_KINDS.get(change.status, 'changed')}, "
        f"with content like {_shown_path(alike[change.path])})"
        for change in changes
        if change.path in alike
    ]
    return lines, [f":(top,exclude,literal){path}" for path in alike]


def _with_withheld_files(diff: str, withheld: list[str]) -> str:
    if not withheld:
        return diff
    more = len(withheld) - _MAX_WITHHELD_FILES_SHOWN
    section = "\n".join(
        [
            _WITHHELD_HEADER,
            *withheld[:_MAX_WITHHELD_FILES_SHOWN],
            *([f"... and {more} more"] if more > 0 else []),
        ]
    )
    return f"{section}\n\n{diff}" if diff else section


def _with_untracked_files(
    tracked: str, untracked: list[str], withheld: list[str]
) -> tuple[str, list[str]]:
    safe = "\n".join(path for path in untracked if path and not is_recognized_secret_path(path))
    secrets = [path for path in untracked if path and is_recognized_secret_path(path)]
    return (
        _combine_tracked_and_untracked(tracked, safe),
        [*withheld, *(f"- {_shown_path(path)} (new)" for path in secrets)],
    )


def _pending_diff_and_withheld_files(workspace_root: Path) -> tuple[str, list[str]]:
    if not _is_inside_git_repo(workspace_root):
        return "", []
    created = hidden_new_files(workspace_root)
    untracked_only = _untracked_paths_if_nothing_else_changed(workspace_root, created)
    if untracked_only:
        return _with_untracked_files("", untracked_only, [])
    head_check = run_process(
        "git",
        ("rev-parse", "--verify", "HEAD"),
        options=ProcessRunOptions(cwd=workspace_root),
    )
    compared = "HEAD" if head_check.returncode == 0 else "--cached"
    withheld, alike = _withheld_changes(workspace_root, compared)
    tracked = _git_output_or_empty(
        workspace_root,
        "diff",
        *EVERY_CHANGE_PATCH_ARGS,
        compared,
        *WITHOUT_AGENT_STATE,
        *_WITHOUT_SECRET_NAMES,
        *alike,
    )
    untracked_raw = (
        _git_output_or_empty(
            workspace_root, "ls-files", "--others", "--exclude-standard", *WITHOUT_AGENT_STATE
        )
        if created is None
        else _sanitize_surrogates("\n".join(created))
    )
    return _with_untracked_files(tracked, untracked_raw.splitlines(), withheld)


def commit_generation_diff(workspace_root: Path) -> str:
    diff, withheld = _pending_diff_and_withheld_files(workspace_root)
    if not withheld:
        return diff
    return f"{diff}\n\n{_UNNAMED_WITHHELD_FILES}" if diff else _UNNAMED_WITHHELD_FILES


def _proposal_diff(workspace_root: Path, proposal_ref: str) -> str:
    base = f"{proposal_ref}^"
    if not _git_output_or_empty(workspace_root, "rev-parse", "--verify", "--quiet", base):
        return ""
    withheld, alike = _withheld_changes(workspace_root, base, proposal_ref)
    diff = _git_output_or_empty(
        workspace_root,
        "diff",
        *EVERY_CHANGE_PATCH_ARGS,
        base,
        proposal_ref,
        "--",
        ".",
        *_WITHOUT_SECRET_NAMES,
        *alike,
    )
    return _with_withheld_files(diff, withheld)


def commit_review_diff(workspace_root: Path, proposal_ref: str | None = None) -> str:
    if proposal_ref and _is_inside_git_repo(workspace_root):
        proposed = _proposal_diff(workspace_root, proposal_ref)
        if proposed:
            return proposed
    pending = _with_withheld_files(*_pending_diff_and_withheld_files(workspace_root))
    return pending or _NO_DIFF_SENTINEL


__all__ = ["commit_generation_diff", "commit_review_diff"]
