from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ralph.git.subprocess_runner import GitRunOptions, run_git

if TYPE_CHECKING:
    from collections.abc import Callable, Hashable, Iterable
    from pathlib import Path

__all__ = ["CommitsOfARebase", "commits_left_out", "commits_with_another_name"]


@dataclass(frozen=True, slots=True)
class CommitsOfARebase:
    before: str
    after: str
    onto: str
    resolved_to_nothing: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Commit:
    sha: str
    author: str
    message: str


def commits_left_out(root: Path, rebase: CommitsOfARebase) -> tuple[str, ...]:
    own = _commits(root, "--no-merges", rebase.before, f"^{rebase.after}")
    if not own:
        return ()
    arrived = _commits(root, rebase.after, f"^{rebase.before}")
    patches = _patch_ids(root, [*own, *arrived])
    files = _files(root, [*own, *arrived])
    came_along: dict[str, str] = {}
    _pair(own, arrived, lambda commit: patches.get(commit.sha), came_along)
    _pair(own, arrived, lambda commit: (commit.author, commit.message), came_along)
    theirs = {commit.sha for commit in _commits(root, rebase.onto, f"^{rebase.before}")}
    replayed = [commit for commit in arrived if commit.sha not in theirs]
    _pair(own, replayed, lambda commit: (commit.author, files.get(commit.sha)), came_along)
    listing = _git(root, "diff-tree", "-r", "--name-only", rebase.before, rebase.after)
    differs = set(listing.split("\n"))
    return tuple(
        commit.sha
        for commit in own
        if commit.sha not in came_along
        and commit.sha not in rebase.resolved_to_nothing
        and not differs.isdisjoint(files.get(commit.sha, "").split("\n")[1:-1])
        and not _changes_nothing(root, commit.sha, rebase.after)
        and not _changes_nothing(
            root, commit.sha, _place_of(commit.sha, own, came_along) or rebase.onto
        )
    )


def commits_with_another_name(root: Path, rebase: CommitsOfARebase) -> tuple[tuple[str, str], ...]:
    own = _commits(root, "--no-merges", rebase.before, f"^{rebase.after}")
    if not own:
        return ()
    arrived = _commits(root, rebase.after, f"^{rebase.before}")
    theirs = {commit.sha for commit in _commits(root, rebase.onto, f"^{rebase.before}")}
    patches = _patch_ids(root, [*own, *arrived])
    files = _files(root, [*own, *arrived])
    replayed = [commit for commit in arrived if commit.sha not in theirs]
    same: dict[str, str] = {}
    _pair(own, replayed, _named, same)
    _pair(
        own,
        [commit for commit in arrived if commit.sha in theirs],
        lambda commit: patches.get(commit.sha),
        same,
    )
    renamed = dict(same)
    _pair(own, replayed, lambda commit: patches.get(commit.sha), renamed)
    _pair(own, replayed, lambda commit: files.get(commit.sha), renamed)
    return tuple((old, new) for old, new in renamed.items() if old not in same)


def _named(commit: _Commit) -> Hashable:
    lines = (line.rstrip() for line in commit.message.splitlines())
    return (commit.author, tuple(line for line in lines if line and not line.startswith("#")))


def _commits(root: Path, *wanted: str) -> list[_Commit]:
    listing = _git(
        root, "log", "--reverse", "--topo-order", "-z", "--format=%H%n%an%n%ae%n%at%n%B", *wanted
    )
    found: list[_Commit] = []
    for entry in listing.split("\0"):
        if entry:
            sha, name, email, time, message = entry.split("\n", 4)
            found.append(_Commit(sha, f"{name}\n{email}\n{time}", message.strip()))
    return found


def _pair(
    own: Iterable[_Commit],
    new: Iterable[_Commit],
    key: Callable[[_Commit], Hashable],
    came_along: dict[str, str],
) -> None:
    taken = set(came_along.values())
    free: dict[Hashable, list[str]] = {}
    for commit in new:
        if commit.sha not in taken:
            free.setdefault(key(commit), []).append(commit.sha)
    free.pop(None, None)
    for commit in own:
        candidates = free.get(key(commit))
        if commit.sha not in came_along and candidates:
            came_along[commit.sha] = candidates.pop(0)


def _place_of(sha: str, own: list[_Commit], came_along: dict[str, str]) -> str:
    place = ""
    for commit in own:
        if commit.sha == sha:
            break
        place = came_along.get(commit.sha, place)
    return place


def _files(root: Path, commits: list[_Commit]) -> dict[str, str]:
    listing = _git(
        root,
        "diff-tree",
        "--stdin",
        "-r",
        "--root",
        "--name-only",
        "--format=%x01%H",
        text="".join(f"{commit.sha}\n" for commit in commits),
    )
    return {sha: files for sha, _line, files in (e.partition("\n") for e in listing.split("\x01"))}


def _patch_ids(root: Path, commits: list[_Commit]) -> dict[str, str]:
    changes = _git(
        root,
        "diff-tree",
        "--stdin",
        "-p",
        "-r",
        "--root",
        text="".join(f"{commit.sha}\n" for commit in commits),
    )
    answer = _git(root, "patch-id", "--stable", text=changes)
    return {sha: patch for patch, sha in (line.split() for line in answer.splitlines())}


def _changes_nothing(root: Path, sha: str, place: str) -> bool:
    merged = run_git(
        ("merge-tree", "--write-tree", "--no-messages", f"--merge-base={sha}^", place, sha),
        cwd=root,
        label="left-out:merge-tree",
    )
    return (
        merged.returncode == 0
        and merged.stdout.strip() == _git(root, "rev-parse", f"{place}^{{tree}}").strip()
    )


def _git(root: Path, *args: str, text: str | None = None) -> str:
    options = GitRunOptions(text=False, undecodable="surrogateescape", input_data=text)
    answer = run_git(args, cwd=root, label=f"left-out:{args[0]}", options=options)
    if answer.returncode != 0:
        raise RuntimeError(f"`git {args[0]}` failed: {answer.stderr.strip()[:200]}")
    return answer.stdout
