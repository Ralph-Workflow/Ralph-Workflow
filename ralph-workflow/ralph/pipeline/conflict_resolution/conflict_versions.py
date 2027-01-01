from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ralph.git.errors import GitOperationError
from ralph.git.merge import conflict_stage_entries
from ralph.git.subprocess_runner import run_git
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_PLACEHOLDER
from ralph.mcp.tools.names import RalphToolName
from ralph.process.manager import SubprocessError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from ralph.git.git_run_result import GitRunResult

__all__ = [
    "VersionCalls",
    "file_version_calls",
    "mainline_commit_lines",
    "mainline_tip",
    "version_names",
    "work_is_being_put_back",
]

_GITLINK_MODE: Final = "160000"
_MAX_COMMITS: Final = 20
_MAX_SUBJECT_CHARS: Final = 120
_GIT_FAILURES: Final = (SubprocessError, GitOperationError, OSError, RuntimeError, ValueError)


def _run(root: Path, label: str, *args: str) -> GitRunResult:
    return run_git(args, cwd=root, label=label)


def _git(root: Path, label: str, *args: str) -> str:
    result = _run(root, label, *args)
    return result.stdout if result.returncode == 0 else ""


@dataclass(frozen=True)
class VersionCalls:
    by_path: Mapping[str, tuple[str, ...]]
    complete: bool


def _text_blobs(root: Path, blobs: Sequence[str]) -> frozenset[str]:
    if not blobs:
        return frozenset()
    found: set[str] = set()
    for listing in ("-l", "-L"):
        result = run_git(
            ("grep", "--no-color", "-I", listing, "-e", "", *blobs),
            cwd=root,
            label="git-conflict-text-versions",
        )
        if result.returncode not in {0, 1}:
            raise GitOperationError("git-conflict-text-versions", result.stderr.strip())
        found.update(result.stdout.split())
    return frozenset(found)


def _head_lookup(root: Path, name: str) -> GitRunResult:
    lookup = ("rev-parse", "--verify", "--quiet", name)
    return _run(root, "git-conflict-merge-head", *lookup)


def _merge_in_progress(root: Path) -> bool:
    return _head_lookup(root, "MERGE_HEAD").returncode == 0


def work_is_being_put_back(root: Path) -> bool:
    heads = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")
    try:
        return all(_head_lookup(root, name).returncode == 1 for name in heads)
    except _GIT_FAILURES:
        return False


def _put_back_or_applied(root: Path) -> str:
    if work_is_being_put_back(root):
        return "the work being put back on top of it"
    return "the change being applied to it"


def version_names(root: Path, target: str, *, rebasing: bool) -> dict[int, str]:
    if rebasing:
        return {
            1: "common base, the file before the replayed commit",
            2: f"`{target}`, with your commits replayed so far",
            3: "the replayed commit",
        }
    if not _merge_in_progress(root):
        return {
            1: "common base",
            2: "the branch as it is now",
            3: _put_back_or_applied(root),
        }
    return {
        1: "common base",
        2: "the feature branch",
        3: f"`{target}`",
    }


def _code(text: str) -> str:
    longest = run = 0
    for char in text:
        run = run + 1 if char == "`" else 0
        longest = max(longest, run)
    fence = "`" * (longest + 1)
    space = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{space}{text}{space}{fence}"


def _call(tool: RalphToolName, **arguments: object) -> str:
    name = tool.prompt_reference(tool_name_prefix=TOOL_NAME_PREFIX_PLACEHOLDER)
    return f"{name} with {_code(json.dumps(arguments, ensure_ascii=False))}"


def file_version_calls(
    root: Path, paths: Sequence[str], *, target: str, rebasing: bool
) -> VersionCalls:
    if not paths:
        return VersionCalls({}, complete=True)
    try:
        entries = conflict_stage_entries(root, paths)
        files = {
            path: {stage: blob for stage, (mode, blob) in stages.items() if mode != _GITLINK_MODE}
            for path, stages in entries.items()
        }
        blobs = {blob for stages in files.values() for blob in stages.values()}
        text = _text_blobs(root, sorted(blobs))
        names = version_names(root, target, rebasing=rebasing)
    except _GIT_FAILURES:
        return VersionCalls({}, complete=False)
    calls = {
        path: tuple(
            f"{names[stage]}: {_call(RalphToolName.GIT_SHOW, ref=f':{stage}:{path}')}"
            for stage, blob in sorted(files.get(path, {}).items())
            if blob in text
        )
        for path in paths
    }
    return VersionCalls(calls, complete=not entries.failures)


def mainline_tip(root: Path, target: str, replayed_sha: str | None) -> str:
    if replayed_sha is None:
        return _head_lookup(root, "MERGE_HEAD").stdout.strip()
    return _git(root, "git-conflict-onto", "merge-base", "HEAD", target).strip()


def _mainline_range(root: Path, target: str, replayed_sha: str | None) -> str:
    tip = mainline_tip(root, target, replayed_sha)
    return f"{replayed_sha or 'HEAD'}..{tip}" if tip else ""


def _one_line(text: str) -> str:
    printable = "".join(char if char.isprintable() else " " for char in text)
    flat = " ".join(printable.split())
    return flat if len(flat) <= _MAX_SUBJECT_CHARS else f"{flat[: _MAX_SUBJECT_CHARS - 1]}\u2026"


def mainline_commit_lines(
    root: Path, paths: Sequence[str], *, target: str, replayed_sha: str | None
) -> tuple[str, ...]:
    if not paths:
        return ()
    try:
        commits = _mainline_range(root, target, replayed_sha)
        listed = commits and _git(
            root,
            "git-conflict-mainline-commits",
            "rev-list",
            f"--max-count={_MAX_COMMITS + 1}",
            "--pretty=tformat:%h %s",
            commits,
            "--",
            *(f":(literal){path}" for path in paths),
        )
    except _GIT_FAILURES:
        return ()
    found = [line.partition(" ") for line in listed.split("\n")[1::2]]
    lines = [f"`{sha}` {_code(_one_line(subject) or '-')}" for sha, _, subject in found]
    if len(lines) <= _MAX_COMMITS:
        return tuple(lines)
    everything = _call(RalphToolName.GIT_LOG, ref=commits, path=list(paths), count=1000)
    return (*lines[:_MAX_COMMITS], f"older ones: {everything}")
