from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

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
    "Their names look like secrets, so what is in them is not shown. Do not open or quote them. "
    "Normally such a file is not committed."
)
_UNNAMED_WITHHELD_FILES: Final[str] = (
    "## Recognized secret changes\n"
    "[redacted: the content of files whose names look like secrets is not shown]"
)
_MAX_WITHHELD_FILES_SHOWN: Final[int] = 100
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


def _changed_names(workspace_root: Path, *args: str) -> list[tuple[str, str, str]] | None:
    result = run_process(
        "git",
        ("diff", "--name-status", "-z", *EVERY_CHANGE_ARGS, *args),
        options=ProcessRunOptions(cwd=workspace_root),
    )
    if result.returncode != 0:
        return None
    fields = iter(_sanitize_surrogates(result.stdout).split("\0"))
    changes: list[tuple[str, str, str]] = []
    for status in fields:
        source = path = next(fields, "")
        if status.startswith(("R", "C")):
            path = next(fields, "")
        if path:
            changes.append((status[:1], source, path))
    return changes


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
            (path, source)
            for _, source, path in changes
            if path != source and not is_recognized_secret_path(path)
        )
    return found


def _withheld_changes(workspace_root: Path, *revisions: str) -> tuple[list[str], list[str]]:
    changes = _changed_names(workspace_root, "--no-renames", *revisions, "--") or []
    secrets = [(status, path) for status, _, path in changes if is_recognized_secret_path(path)]
    others = [(status, path) for status, _, path in changes if not is_recognized_secret_path(path)]
    lines = [
        f"- {_shown_path(path)} ({_CHANGE_KINDS.get(status, 'changed')})"
        for status, path in secrets
    ]
    withheld: list[str] = []
    for kind, compared in (("A", revisions), ("D", ("-R", *revisions))):
        alike = _files_like_a_secret(
            workspace_root,
            [path for status, path in secrets if status != kind],
            [path for status, path in others if status == kind],
            *compared,
        )
        lines += [
            f"- {_shown_path(path)} ({_CHANGE_KINDS[kind]}, with content like {_shown_path(secret)})"
            for path, secret in alike.items()
        ]
        withheld += alike
    return lines, [f":(top,exclude,literal){path}" for path in withheld]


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
