from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from typing import TYPE_CHECKING

from loguru import logger

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.merge_obstructions import ancestry_state
from ralph.git.rebase.commits_left_out import (
    CommitsOfARebase,
    commits_left_out,
    commits_with_another_name,
)
from ralph.git.subprocess_runner import run_git
from ralph.pipeline._rebase_starts import forget_rebase_starts, open_rebase_starts
from ralph.pipeline.auto_integrate_record import read_record, write_record

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.pipeline.auto_integrate_record import IntegrationRecord

__all__ = [
    "commits_a_landing_lacks",
    "note_a_stop_resolved_to_nothing",
    "with_stops_noted_meanwhile",
]


def commits_a_landing_lacks(root: Path, target: str, commit: str) -> str:
    try:
        rebases = _rebases_of_this_run(root, commit)
        found = [(rebase, _unlike(root, rebase, commit)) for rebase in rebases]
        whole = {rebase.before for rebase, unlike in found if not unlike}
        judged = {rebase.before for rebase in rebases}
        whole |= {
            sha
            for sha in open_rebase_starts(root)
            if sha not in judged and ancestry_state(root, sha, commit)
        }
        forget_rebase_starts(root, frozenset(whole))
    except GIT_CALL_FAILURES as exc:
        return f"git did not say whether every commit of this run is in the landing: {exc}"
    return next(
        (
            f"{unlike}. Nothing landed on {target}, and the next landing takes them along. The "
            f"branch as it was before the rebase is {rebase.before}"
            for rebase, unlike in found
            if unlike
        ),
        "",
    )


def _rebases_of_this_run(root: Path, commit: str) -> list[CommitsOfARebase]:
    record = read_record(root)
    rebases: dict[str, CommitsOfARebase] = {}
    if (
        record is not None
        and record.operation_kind == "feature_integrate"
        and record.pre_target_sha
        and commit == record.integrated_feature_sha
    ):
        rebases[record.pre_feature_sha] = CommitsOfARebase(
            before=record.pre_feature_sha,
            after=commit,
            onto=record.pre_target_sha,
            resolved_to_nothing=record.stops_resolved_to_nothing,
        )
    starts = open_rebase_starts(root)
    if starts:
        for before, after, onto in _finished_rebases(root):
            if before in starts:
                rebases[before] = CommitsOfARebase(
                    before=before,
                    after=after,
                    onto=onto,
                    resolved_to_nothing=starts[before].resolved_to_nothing,
                )
    return [rebase for rebase in rebases.values() if _is_readable(root, rebase)]


def _finished_rebases(root: Path) -> list[tuple[str, str, str]]:
    head = run_git(("symbolic-ref", "--quiet", "HEAD"), cwd=root, label="landing-lacks:branch")
    branch = head.stdout.strip()
    if head.returncode != 0:
        return []
    moves = run_git(
        ("log", "-g", "--format=%H %gs", branch, "--"), cwd=root, label="landing-lacks:moves"
    )
    if moves.returncode != 0:
        raise RuntimeError(f"the log of {branch} cannot be read: {moves.stderr.strip()[:200]}")
    finish = f"rebase (finish): {branch} onto "
    lines = [line.partition(" ") for line in moves.stdout.splitlines()]
    return [
        (earlier[0], later[0], later[2].removeprefix(finish))
        for earlier, later in zip(lines[:0:-1], lines[-2::-1], strict=True)
        if later[2].startswith(finish)
    ]


def _unlike(root: Path, rebase: CommitsOfARebase, commit: str) -> str:
    now = replace(rebase, after=commit)
    lost = set(_missing(root, rebase))
    missing = [sha for sha in _missing(root, now) if sha in lost] if lost else []
    if missing:
        return (
            f"the rebase left out {len(missing)} commit(s) of this run. "
            f"`git cherry-pick {' '.join(missing)}` brings them back. To leave one out for good, run "
            f"`git commit --allow-empty -C {missing[0]}`"
        )
    renamed = _renamed(root, now) if _renamed(root, rebase) else ()
    if not renamed:
        return ""
    names = ", ".join(f"{old} (now {new})" for old, new in renamed)
    return (
        f"the rebase gave {len(renamed)} commit(s) of this run another author or message: {names}. "
        f"`git merge {rebase.before}` adds the original commits"
    )


def _is_readable(root: Path, rebase: CommitsOfARebase) -> bool:
    gone = _unreadable(root, (rebase.before, rebase.onto))
    if gone:
        logger.warning(
            "{} is not in the repository {} any more, so Ralph cannot compare the commits from "
            "before the rebase; it lands what its record names",
            gone,
            root,
        )
    return not gone


_missing = lru_cache(maxsize=16)(commits_left_out)
_renamed = lru_cache(maxsize=16)(commits_with_another_name)


def _unreadable(root: Path, commits: tuple[str, ...]) -> str:
    for commit in commits:
        read = run_git(
            ("cat-file", "-e", f"{commit}^{{commit}}"), cwd=root, label="landing-lacks:readable"
        )
        if read.returncode != 0:
            return commit
    return ""


def note_a_stop_resolved_to_nothing(root: Path) -> None:
    record = read_record(root)
    if record is None:
        return
    read = run_git(
        ("rev-parse", "REBASE_HEAD", "HEAD^{tree}"),
        cwd=root,
        label="landing-lacks:stop",
    )
    written = run_git(("write-tree",), cwd=root, label="landing-lacks:index")
    if read.returncode != 0 or written.returncode != 0:
        return
    stop, tree = read.stdout.split()
    if written.stdout.strip() == tree and stop not in record.stops_resolved_to_nothing:
        noted = (*record.stops_resolved_to_nothing, stop)
        write_record(root, record.model_copy(update={"stops_resolved_to_nothing": noted}))


def with_stops_noted_meanwhile(root: Path, record: IntegrationRecord) -> IntegrationRecord:
    written = read_record(root)
    if written is None or written.pre_feature_sha != record.pre_feature_sha:
        return record
    return record.model_copy(
        update={"stops_resolved_to_nothing": written.stops_resolved_to_nothing}
    )
