from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING

from loguru import logger

from ralph.git.merge import branch_sha
from ralph.git.subprocess_runner import GitRunOptions, run_git

if TYPE_CHECKING:
    from pathlib import Path


PUSH_TIMEOUT_SECONDS = 30.0

REF_QUERY_TIMEOUT_SECONDS = 10.0

UP_TO_DATE_DETAIL = "remote ref already equals the local branch tip"


_BEHIND_REMOTE = frozenset({"[rejected] (fetch first)", "[rejected] (non-fast-forward)"})
_REF_NOT_UPDATED = "[remote rejected] (failed to update ref)"
_REF_MOVED_DURING_PUSH = re.compile(
    r"\[remote rejected\] \((?:"
    r"cannot lock ref '[^']+': (?:is at [0-9a-f]+ but expected [0-9a-f]+|reference already exists)"
    r"|incorrect old value provided"
    r"|reference already exists"
    r")\)"
)


PushStatus = StrEnum(
    "PushStatus",
    {
        "PUSHED": "pushed",
        "CREATED": "created",
        "NON_FAST_FORWARD": "non_fast_forward",
        "TIMEOUT": "timeout",
        "AUTH_FAILED": "auth_failed",
        "HOOK_REJECTED": "hook_rejected",
        "UNREACHABLE": "unreachable",
        "MISSING_REMOTE": "missing_remote",
    },
)


@dataclass(frozen=True, slots=True)
class PushResult:
    status: PushStatus
    remote: str
    branch: str
    detail: str = ""
    lost_race: bool = False

    @property
    def success(self) -> bool:
        return self.status in {PushStatus.PUSHED, PushStatus.CREATED}

    @property
    def summary(self) -> str:
        if self.status is PushStatus.PUSHED:
            if self.detail == UP_TO_DATE_DETAIL:
                return f"{self.branch} already published to {self.remote}"
            return f"pushed {self.branch} to {self.remote}"
        if self.status is PushStatus.CREATED:
            return f"created {self.remote}/{self.branch}"
        if self.status is PushStatus.MISSING_REMOTE:
            return f"remote '{self.remote}' not configured"
        return f"push of {self.branch} to {self.remote} failed: {self.detail or self.status.value}"


def _list_remotes(repo_root: Path) -> list[str]:
    try:
        result = run_git(("remote",), cwd=repo_root, label="git-list-remotes")
    except (OSError, FileNotFoundError) as exc:
        logger.debug("auto_integrate_push: `git remote` could not be launched: {}", exc)
        return []
    if result.returncode != 0:
        return []
    names: list[str] = []
    for raw in result.stdout.splitlines():
        name = raw.strip()
        if name and name not in names:
            names.append(name)
    return names


def _classify_failure(detail: str) -> PushStatus:
    text = detail.lower()
    if "timed out" in text or "timeout" in text:
        return PushStatus.TIMEOUT
    if any(
        token in text
        for token in (
            "permission denied",
            "authentication",
            "publickey",
            "terminal prompts disabled",
        )
    ):
        return PushStatus.AUTH_FAILED
    if "hook declined" in text or "pre-receive hook declined" in text or "hook rejected" in text:
        return PushStatus.HOOK_REJECTED
    return PushStatus.UNREACHABLE


def _remote_ref_sha(repo_root: Path, remote: str, branch: str) -> str | None:
    try:
        result = run_git(
            ("ls-remote", "--", remote, f"refs/heads/{branch}"),
            cwd=repo_root,
            label=f"git-ls-remote-{remote}",
            options=GitRunOptions(timeout=REF_QUERY_TIMEOUT_SECONDS),
        )
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as exc:
        logger.debug("auto_integrate_push: `git ls-remote` could not be launched: {}", exc)
        return None
    if result.returncode != 0:
        return None
    wanted = f"refs/heads/{branch}"
    for raw in result.stdout.splitlines():
        sha, _tab, ref = raw.partition("\t")
        if ref.strip() == wanted:
            return sha.strip() or None
    return None


def _ref_answer(porcelain: str, refs: str) -> tuple[str, str]:
    for line in porcelain.splitlines():
        flag, _tab, rest = line.partition("\t")
        pushed, _tab, answer = rest.partition("\t")
        if pushed == refs:
            return flag, answer.strip()
    return "", ""


def _push_to_remote(
    repo_root: Path, remote: str, branch: str, source: str, *, timeout_seconds: float
) -> PushResult:
    refs = f"{source}:refs/heads/{branch}"
    try:
        result = run_git(
            (
                "-c",
                "core.hooksPath=/dev/null",
                "push",
                "--porcelain",
                "--",
                remote,
                refs,
            ),
            cwd=repo_root,
            label=f"git-push-to-{remote}",
            options=GitRunOptions(timeout=timeout_seconds),
        )
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as exc:
        detail = f"{type(exc).__name__}: {exc}"
        return PushResult(_classify_failure(detail), remote, branch, detail)
    flag, answer = _ref_answer(result.stdout or "", refs)
    detail = " ".join([answer, *(result.stderr or "").split()]).strip()
    if result.returncode == 0:
        status = PushStatus.CREATED if flag == "*" else PushStatus.PUSHED
        return PushResult(status, remote, branch, detail)
    if answer in _BEHIND_REMOTE:
        return PushResult(PushStatus.NON_FAST_FORWARD, remote, branch, detail, lost_race=True)
    return PushResult(
        _classify_failure(answer or detail),
        remote,
        branch,
        detail or "push failed",
        lost_race=_REF_MOVED_DURING_PUSH.fullmatch(answer) is not None,
    )


def _remote_moved(repo_root: Path, remote: str, branch: str, before: str | None) -> bool:
    if before is None:
        return False
    now = _remote_ref_sha(repo_root, remote, branch)
    return now is not None and now != before


def push_branch_to_single_remote(
    repo_root: Path,
    branch: str,
    *,
    remote: str,
    timeout_seconds: float = PUSH_TIMEOUT_SECONDS,
    commit: str | None = None,
) -> PushResult:
    if not isinstance(remote, str) or not remote.strip() or remote not in _list_remotes(repo_root):
        return PushResult(
            PushStatus.MISSING_REMOTE, remote if isinstance(remote, str) else "", branch
        )
    remote_sha = _remote_ref_sha(repo_root, remote, branch)
    if remote_sha is not None and remote_sha == (commit or branch_sha(repo_root, branch)):
        logger.debug(
            "auto_integrate_push: '{}' already published to '{}'; push skipped", branch, remote
        )
        return PushResult(PushStatus.PUSHED, remote, branch, UP_TO_DATE_DETAIL)
    source = commit or f"refs/heads/{branch}"
    result = _push_to_remote(repo_root, remote, branch, source, timeout_seconds=timeout_seconds)
    if result.success:
        return result
    logger.debug(
        "auto_integrate_push: push of '{}' to '{}' failed: {}", branch, remote, result.detail
    )
    if result.detail.startswith(_REF_NOT_UPDATED) and _remote_moved(
        repo_root, remote, branch, remote_sha
    ):
        return replace(result, lost_race=True)
    return result


__all__ = [
    "PUSH_TIMEOUT_SECONDS",
    "REF_QUERY_TIMEOUT_SECONDS",
    "UP_TO_DATE_DETAIL",
    "PushResult",
    "PushStatus",
    "push_branch_to_single_remote",
]
