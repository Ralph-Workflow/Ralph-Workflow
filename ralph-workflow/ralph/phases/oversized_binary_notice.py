from __future__ import annotations

import os
from time import monotonic
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.diff_entry import DiffEntry
from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.phases._agent_internal_paths import is_agent_internal_path
from ralph.phases._commit_review_tripwires import TripwireThresholds, evaluate_tripwires
from ralph.phases.commit_review_sent_back import LARGE_BINARY_WAY_OUT, named_large_files

if TYPE_CHECKING:
    from pathlib import Path

GIT_LIMIT_SECONDS: Final[float] = 2.0
_SNIFFED_BYTES: Final[int] = 8000
_CONVERTING_ATTRIBUTES: Final = ("filter", "working-tree-encoding")


def oversized_binary_notice(repo_root: Path, limit: int) -> str | None:
    started = monotonic()
    try:
        entries = [
            entry
            for path in _changed_paths(repo_root)
            if (entry := _large_binary(repo_root, path, limit)) is not None
        ]
        if not entries:
            return None
        left = max(0.0, GIT_LIMIT_SECONDS - (monotonic() - started))
        converted = _converted_by_git(repo_root, [entry.path for entry in entries], left)
    except GIT_FAILURES as exc:
        logger.debug("No early size notice, git did not say what would be stored: {}", exc)
        return None
    report = evaluate_tripwires(
        [entry for entry in entries if entry.path not in converted],
        0,
        TripwireThresholds(binary_size_limit=limit),
    )
    large = [finding for finding in report.soft if finding.category == "binary_size"]
    if not large:
        return None
    return (
        "Not complete yet: commit review will send this work back. "
        f"{named_large_files(large, binary_size_limit=limit)}.\n{LARGE_BINARY_WAY_OUT}\n"
        "Then declare completion again. This notice appears only once."
    )


def _changed_paths(repo_root: Path) -> list[str]:
    result = run_git(
        ("status", "--porcelain", "-z", "--untracked-files=all", "--no-renames"),
        cwd=repo_root,
        label="declare-complete:changed-files",
        options=GitRunOptions(
            timeout=GIT_LIMIT_SECONDS, check=True, env={"GIT_OPTIONAL_LOCKS": "0"}
        ),
    )
    paths = [entry[3:] for entry in result.stdout.split("\0") if entry]
    return [
        path
        for path in paths
        if not path.startswith(".agent/") and not is_agent_internal_path(path)
    ]


def _converted_by_git(repo_root: Path, paths: list[str], seconds: float) -> set[str]:
    listed = run_git(
        ("check-attr", "-z", "--stdin", *_CONVERTING_ATTRIBUTES),
        cwd=repo_root,
        label="declare-complete:converted-files",
        options=GitRunOptions(
            timeout=seconds,
            check=True,
            input_data=b"\0".join(os.fsencode(path) for path in paths),
        ),
    ).stdout.split("\0")
    return {
        path
        for path, value in zip(listed[::3], listed[2::3], strict=False)
        if value not in {"unspecified", "unset"}
    }


def _large_binary(repo_root: Path, path: str, limit: int) -> DiffEntry | None:
    file = repo_root / path
    try:
        if file.is_symlink() or not file.is_file() or (size := file.stat().st_size) <= limit:
            return None
        with file.open("rb") as stream:
            is_binary = b"\0" in stream.read(_SNIFFED_BYTES)
    except OSError:
        return None
    return DiffEntry(
        path=path,
        status="M",
        old_mode="100644",
        new_mode="100644",
        size=size,
        is_binary=is_binary,
    )


__all__ = ["oversized_binary_notice"]
