from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.kept_versions import KEPT_FOR, KEPT_VERSIONS_PREFIX
from ralph.git.rebase.commits_left_out import CommitsOfARebase, commits_left_out
from ralph.git.subprocess_runner import run_git
from ralph.pipeline.auto_integrate_record import read_record

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["may_delete_backup_ref"]

_KEPT_AS: Final = "left-out"


def may_delete_backup_ref(root: Path, backup_ref: str) -> bool:
    try:
        read = run_git(
            ("rev-parse", "--verify", f"{backup_ref}^{{commit}}"),
            cwd=root,
            label="backup-ref-release:commit",
        )
        if read.returncode != 0:
            return True
        before = read.stdout.strip()
        missing = _left_out(root, before)
        if missing:
            _keep(root, before, missing)
    except GIT_CALL_FAILURES as exc:
        logger.warning(
            "{} of {} stays, because git did not say whether its commits landed: {}",
            backup_ref,
            root,
            exc,
        )
        return False
    return True


def _left_out(root: Path, before: str) -> tuple[str, ...]:
    after, onto = (
        _git(root, *wanted).strip()
        for wanted in (("rev-parse", "HEAD^{commit}"), ("merge-base", before, "HEAD"))
    )
    record = read_record(root)
    noted = () if record is None else record.stops_resolved_to_nothing
    return commits_left_out(
        root,
        CommitsOfARebase(before=before, after=after, onto=onto, resolved_to_nothing=noted),
    )


def _keep(root: Path, before: str, missing: tuple[str, ...]) -> None:
    today = datetime.now(UTC).date().isoformat()
    ref = f"{KEPT_VERSIONS_PREFIX}{_KEPT_AS}/{today}_{before}"
    _git(root, "update-ref", "--no-deref", ref, before)
    if _git(root, "rev-parse", ref).strip() != before:
        raise RuntimeError(f"{ref} does not hold {before}")
    logger.warning(
        "{} commit(s) from before the rebase are not in the branch of {}: {}. They are kept in {} "
        "for {} days; `git cherry-pick` brings them back",
        len(missing),
        root,
        ", ".join(missing),
        ref,
        KEPT_FOR.days,
    )


def _git(root: Path, *args: str) -> str:
    answer = run_git(args, cwd=root, label=f"backup-ref-release:{args[0]}")
    if answer.returncode != 0:
        raise RuntimeError(f"`git {args[0]}` failed: {answer.stderr.strip()[:200]}")
    return answer.stdout
