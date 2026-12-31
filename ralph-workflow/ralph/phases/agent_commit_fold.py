from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, NamedTuple

from loguru import logger

from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.pipeline.integration_observation import InProgressKind, read_in_progress_kind
from ralph.policy.models import PipelinePolicy

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

AGENT_WORK_BASE_REF: Final[str] = "refs/worktree/ralph/agent-work-base"
AGENT_WORK_STOPPED_REF: Final[str] = "refs/worktree/ralph/agent-work-stopped"
_AGENT_WORK_SEEN_REF: Final[str] = "refs/worktree/ralph/agent-work-seen"
FOLDED_AGENT_COMMITS_PREFIX: Final[str] = "refs/worktree/ralph/folded-agent-commits"
AGENT_COMMIT_SUBJECTS_PATH: Final[str] = ".agent/tmp/agent_commit_subjects.md"

_MAX_UNPUBLISHED_COMMITS: Final[int] = 50
_MAX_SUBJECT_CHARS: Final[int] = 200
_REFLOG_DEPTH: Final[int] = 500
_PLAIN_COMMIT_ACTIONS: Final[str] = r"^commit\( (amend)\)\{0,1\}:"
_PLAIN_COMMIT: Final = re.compile(r"commit(?: \(amend\))?:")
_REBASE_START: Final = re.compile(r"[^:]*\(start\): checkout ")
_KEPT_FOLDS: Final[int] = 20
_SHOWN_COMMITS: Final[int] = 10
_SHOWN_SUBJECT_CHARS: Final[int] = 60
_FIELD: Final[str] = "\x00"
_COMMIT_FORMAT: Final[str] = "%x00".join(("%H", "%h", "%gs", "%an <%ae>", "%cn <%ce>", "%at", "%s"))
_FOLD_REFLOG_MESSAGE: Final[str] = "ralph: fold agent commits into the proposal"
_NO_REFLOG_HINT: Final[str] = (
    ". Git keeps no history of HEAD in this worktree. After `git config core.logAllRefUpdates true` "
    "Ralph Workflow can fold such commits"
)
_SUBJECTS_HEADER: Final[str] = (
    "Subjects of the commits agents made themselves for this change, oldest first. "
    "Their content is part of the pending diff.\n\n"
)


class _AgentCommits(NamedTuple):
    head: str
    parent: str
    shas: tuple[str, ...]


class _Commit(NamedTuple):
    sha: str
    short: str
    action: str
    author: str
    committer: str
    date: str
    subject: str

    @property
    def written(self) -> tuple[str, str, str]:
        return self.author, self.date, self.subject


def _items(
    repo_root: Path, args: tuple[str, ...], label: str, *, end: str = "\n"
) -> list[str] | None:
    result = run_git(args, cwd=repo_root, label=label, options=GitRunOptions(text=False))
    if result.returncode != 0:
        return None
    return result.stdout.removesuffix(end).split(end) if result.stdout else []


def _readable(text: str, limit: int) -> str:
    clean = " ".join("".join(char if char.isprintable() else " " for char in text).split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def _resolved(repo_root: Path, revision: str) -> str | None:
    found = _items(
        repo_root,
        ("rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"),
        "commit-review:agent-commit-resolve",
    )
    return found[0] if found else None


def _plain_commit_shas(repo_root: Path) -> set[str]:
    fields = _items(
        repo_root,
        (
            "log",
            "--no-show-signature",
            "--walk-reflogs",
            "--basic-regexp",
            "-z",
            f"--max-count={_REFLOG_DEPTH}",
            f"--grep-reflog={_PLAIN_COMMIT_ACTIONS}",
            "--format=%H%x00%an <%ae>%x00%cn <%ce>",
            "HEAD",
            "--",
        ),
        "commit-review:agent-commit-reflog",
        end=_FIELD,
    )
    if fields is None:
        raise RuntimeError("the history of HEAD cannot be read")
    author = _own_identity(repo_root, "GIT_AUTHOR_IDENT")
    committer = _own_identity(repo_root, "GIT_COMMITTER_IDENT")
    return {
        sha
        for sha, wrote, committed in zip(fields[::3], fields[1::3], fields[2::3], strict=True)
        if author in (None, wrote) and committer in (None, committed)
    }


def _own_identity(repo_root: Path, variable: str) -> str | None:
    lines = _items(repo_root, ("var", variable), "commit-review:agent-commit-identity")
    return lines[0].rsplit(" ", 2)[0] if lines else None


def mark_agent_work_started(repo_root: Path) -> None:
    try:
        _delete_ref(repo_root, AGENT_WORK_STOPPED_REF)
        if _resolved(repo_root, AGENT_WORK_BASE_REF) is not None:
            return
        head = _resolved(repo_root, "HEAD")
        if head is None:
            return
        for ref in (_AGENT_WORK_SEEN_REF, AGENT_WORK_BASE_REF):
            _write_ref(repo_root, ref, head)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Could not record where the agents' work starts: {}", exc)


def commits_go_through_ralph(pipeline_policy: object) -> bool:
    return isinstance(pipeline_policy, PipelinePolicy) and any(
        phase.role == "commit" for phase in pipeline_policy.phases.values()
    )


def forget_agent_work(repo_root: Path) -> None:
    try:
        for ref in (AGENT_WORK_BASE_REF, AGENT_WORK_STOPPED_REF):
            _delete_ref(repo_root, ref)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Could not clear where the agents' work started: {}", exc)


def record_agent_work_stopped(repo_root: Path) -> None:
    try:
        head = _resolved(repo_root, "HEAD")
        if head is not None and _resolved(repo_root, AGENT_WORK_BASE_REF) is not None:
            _write_ref(repo_root, AGENT_WORK_STOPPED_REF, head)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Could not record where the agents' work stopped: {}", exc)


def resume_agent_work(repo_root: Path, target: str | None = None) -> None:
    try:
        base = _resolved(repo_root, AGENT_WORK_BASE_REF)
        head = _resolved(repo_root, "HEAD")
        if base is None or head is None or head == base:
            return
        stopped = _resolved(repo_root, AGENT_WORK_STOPPED_REF)
        if stopped is not None and _is_ancestor(repo_root, head, stopped):
            return
        _announce_unfolded(repo_root, base, target)
        _write_ref(repo_root, AGENT_WORK_BASE_REF, head)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Could not check for commits made while the run was stopped: {}", exc)


def _write_ref(repo_root: Path, ref: str, sha: str) -> None:
    written = run_git(
        ("update-ref", ref, sha), cwd=repo_root, label="commit-review:agent-commit-mark"
    )
    if written.returncode != 0:
        raise RuntimeError(written.stderr)


def _delete_ref(repo_root: Path, ref: str) -> None:
    if _resolved(repo_root, ref) is None:
        return
    deleted = run_git(
        ("update-ref", "-d", ref), cwd=repo_root, label="commit-review:agent-commit-forget"
    )
    if deleted.returncode != 0:
        raise RuntimeError(deleted.stderr)


def forget_agent_commit_subjects(repo_root: Path) -> None:
    try:
        (repo_root / AGENT_COMMIT_SUBJECTS_PATH).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not clear the subjects of the agents' own commits: {}", exc)


def fold_agent_commits(repo_root: Path) -> int:
    return _fold_guarded(repo_root, target=None, require_base=False)


def fold_agent_commits_before_integration(repo_root: Path, target: str | None) -> int:
    return _fold_guarded(repo_root, target=target, require_base=True)


def _fold_guarded(repo_root: Path, *, target: str | None, require_base: bool) -> int:
    try:
        base = _resolved(repo_root, AGENT_WORK_BASE_REF)
        if base is None and (
            require_base
            or _resolved(repo_root, _AGENT_WORK_SEEN_REF) is not None
            or not _items(repo_root, ("remote",), "commit-review:agent-commit-remotes")
        ):
            return 0
        folded = _fold(repo_root, base, target)
        if folded is None:
            return 0
        if base is not None:
            _announce_unfolded(repo_root, base, target)
            forget_agent_work(repo_root)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning(
            "Could not fold commits made outside Ralph Workflow, so they can land without the "
            "commit review: {}",
            _readable(str(exc), _MAX_SUBJECT_CHARS) or type(exc).__name__,
        )
        return 0
    return folded


def _fold(repo_root: Path, base: str | None, target: str | None) -> int | None:
    operation = read_in_progress_kind(repo_root)
    if operation.value is None:
        raise RuntimeError(operation.reason or "git's state cannot be read")
    unfinished = operation.value is not InProgressKind.NONE
    found = _agent_commits_at_the_tip(repo_root, base, target)
    if found is None:
        return None if unfinished else 0
    if unfinished:
        raise RuntimeError(f"a {_unfinished_name(operation.value)} is unfinished")
    subjects = _subjects(repo_root, found)
    _remember_subjects(repo_root, subjects)
    kept = _keep_originals(repo_root, found.head)
    moved = run_git(
        ("update-ref", "-m", _FOLD_REFLOG_MESSAGE, "HEAD", found.parent, found.head),
        cwd=repo_root,
        label="commit-review:agent-commit-fold",
    )
    if moved.returncode != 0:
        raise RuntimeError(moved.stderr)
    count = len(found.shas)
    logger.warning(
        "Folded {} commit(s) made outside Ralph Workflow into the pending change for the "
        "commit review: {}. Originals: git log -{} {}",
        count,
        _shown(subjects),
        count,
        kept,
    )
    return count


def _shown(subjects: Sequence[str]) -> str:
    shown = "; ".join(_readable(line, _SHOWN_SUBJECT_CHARS) for line in subjects[:_SHOWN_COMMITS])
    hidden = len(subjects) - _SHOWN_COMMITS
    return f"{shown}; and {hidden} more" if hidden > 0 else shown


def _announce_unfolded(repo_root: Path, base: str, target: str | None) -> None:
    try:
        left = _commits(repo_root, "HEAD", "--not", *_landed_elsewhere(repo_root, base, target))
        if not left:
            return
        history = _reflog(repo_root)
        known = _written_by_others(repo_root, base, history)
        known -= _written_by_agents(repo_root, base, history)
        left = [commit for commit in left if commit.written not in known]
        if left:
            logger.warning(
                "{} commit(s) made outside Ralph Workflow since the agents started cannot be "
                "folded, so they land without the commit review: {}{}",
                len(left),
                _shown([f"{commit.short} {commit.subject}" for commit in reversed(left)]),
                "" if history else _NO_REFLOG_HINT,
            )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning(
            "Could not check which commits land without the commit review: {}",
            _readable(str(exc), _MAX_SUBJECT_CHARS) or type(exc).__name__,
        )


def _landed_elsewhere(repo_root: Path, base: str, target: str | None) -> list[str]:
    current = _checked_out(repo_root)
    if target is None:
        own = [f"--exclude={current.removeprefix('refs/heads/')}"] if current else []
        return [base, "--remotes", *own, "--branches"]
    landed = [] if current == f"refs/heads/{target}" else [f"refs/heads/{target}"]
    return [base, "--remotes", *landed]


def _commits(repo_root: Path, *revisions: str) -> list[_Commit]:
    fields = _items(
        repo_root,
        ("log", "--no-show-signature", "-z", f"--format={_COMMIT_FORMAT}", *revisions, "--"),
        "commit-review:agent-commit-left",
        end=_FIELD,
    )
    if fields is None:
        raise RuntimeError("the commits cannot be listed")
    width = len(_Commit._fields)
    if len(fields) % width:
        raise RuntimeError("the list of commits is incomplete")
    return [_Commit(*fields[start : start + width]) for start in range(0, len(fields), width)]


def _reflog(repo_root: Path) -> list[_Commit]:
    return _commits(repo_root, "--walk-reflogs", f"--max-count={_REFLOG_DEPTH}", "HEAD")


def _written_by_others(
    repo_root: Path, base: str, history: Sequence[_Commit]
) -> set[tuple[str, str, str]]:
    before = _commits(repo_root, base, "--not", "HEAD")
    by_ralph = [entry for entry in history if not entry.action]
    return {commit.written for commit in (*before, *by_ralph)}


def _written_by_agents(
    repo_root: Path, base: str, history: Sequence[_Commit]
) -> set[tuple[str, str, str]]:
    start = next(
        (
            index
            for index, entry in enumerate(history)
            if entry.sha == base and not _REBASE_START.match(entry.action)
        ),
        0,
    )
    author = _own_identity(repo_root, "GIT_AUTHOR_IDENT")
    committer = _own_identity(repo_root, "GIT_COMMITTER_IDENT")
    return {
        entry.written
        for entry in history[:start]
        if _PLAIN_COMMIT.match(entry.action)
        and author in (None, entry.author)
        and committer in (None, entry.committer)
    }


def _moved_agent_commits(repo_root: Path, base: str) -> set[str]:
    history = _reflog(repo_root)
    by_agents = _written_by_agents(repo_root, base, history)
    by_agents -= _written_by_others(repo_root, base, history)
    if not by_agents:
        return set()
    return {
        commit.sha
        for commit in _commits(repo_root, "HEAD", "--not", base, "--remotes")
        if commit.written in by_agents
    }


def _keeps_everything_of(repo_root: Path, base: str, current: str) -> bool:
    earlier = {commit.written for commit in _commits(repo_root, base, "--not", current)}
    kept = {commit.written for commit in _commits(repo_root, current, "--not", base)}
    return earlier <= kept


def _unfinished_name(kind: InProgressKind) -> str:
    if kind is InProgressKind.SEQUENCER:
        return "cherry-pick or revert"
    return kind.name.lower().replace("_", "-")


def _keep_originals(repo_root: Path, head: str) -> str:
    listed = _items(
        repo_root,
        ("for-each-ref", "--format=%(objectname) %(refname)", f"{FOLDED_AGENT_COMMITS_PREFIX}/"),
        "commit-review:agent-commit-originals",
    )
    if listed is None:
        raise RuntimeError("the kept originals cannot be listed")
    originals = [line.split(" ", 1) for line in listed]
    refs = [ref for _sha, ref in originals if ref.rpartition("/")[2].isdecimal()]
    if refs and [head, refs[-1]] in originals:
        return refs[-1]
    number = int(refs[-1].rpartition("/")[2]) + 1 if refs else 1
    kept = f"{FOLDED_AGENT_COMMITS_PREFIX}/{number:06d}"
    written = run_git(
        ("update-ref", kept, head), cwd=repo_root, label="commit-review:agent-commit-keep"
    )
    if written.returncode != 0:
        raise RuntimeError(written.stderr)
    for old in refs[: len(refs) + 1 - _KEPT_FOLDS] if len(refs) >= _KEPT_FOLDS else ():
        run_git(("update-ref", "-d", old), cwd=repo_root, label="commit-review:agent-commit-drop")
    return kept


def _agent_commits_at_the_tip(
    repo_root: Path, base: str | None, target: str | None
) -> _AgentCommits | None:
    head = _resolved(repo_root, "HEAD")
    if head is None or head == base:
        return None
    parents = _unpublished_parents(repo_root, base, target)
    if not parents or (base is None and len(parents) > _MAX_UNPUBLISHED_COMMITS):
        return None
    plain = _plain_commit_shas(repo_root)
    shas: list[str] = []
    current = head
    if base is None:
        return _everything_from_the_first_plain_commit(head, parents, plain)
    if not plain.issuperset(parents):
        plain |= _moved_agent_commits(repo_root, base)
    while current in plain and len(parents.get(current, ())) == 1:
        shas.append(current)
        current = parents[current][0]
    if not shas:
        return None
    if not _is_ancestor(repo_root, base, current):
        if _is_ancestor(repo_root, current, base):
            current = base
        elif not _keeps_everything_of(repo_root, base, current):
            return None
    return _AgentCommits(head, current, tuple(reversed(shas)))


def _everything_from_the_first_plain_commit(
    head: str, parents: dict[str, tuple[str, ...]], plain: set[str]
) -> _AgentCommits | None:
    oldest_first = list(reversed(parents))
    first = next((index for index, sha in enumerate(oldest_first) if sha in plain), None)
    if first is None or not parents[oldest_first[first]]:
        return None
    shas = tuple(oldest_first[first:])
    return _AgentCommits(head, parents[shas[0]][0], shas)


def _unpublished_parents(
    repo_root: Path, base: str | None, target: str | None
) -> dict[str, tuple[str, ...]]:
    excluded = ["--remotes"]
    if base is not None:
        excluded.append(base)
    if target is not None and not _is_checked_out(repo_root, target):
        excluded.append(f"refs/heads/{target}")
    lines = _items(
        repo_root,
        ("rev-list", "--parents", "HEAD", "--not", *excluded, "--"),
        "commit-review:agent-commit-unpublished",
    )
    if lines is None:
        raise RuntimeError("the unpublished commits cannot be listed")
    parents: dict[str, tuple[str, ...]] = {}
    for line in lines:
        sha, *rest = line.split()
        parents[sha] = tuple(rest)
    return parents


def _is_checked_out(repo_root: Path, branch: str) -> bool:
    return _checked_out(repo_root) == f"refs/heads/{branch}"


def _checked_out(repo_root: Path) -> str | None:
    current = _items(
        repo_root,
        ("rev-parse", "--symbolic-full-name", "HEAD"),
        "commit-review:agent-commit-branch",
    )
    return current[0] if current else None


def _is_ancestor(repo_root: Path, ancestor: str, descendant: str) -> bool:
    result = run_git(
        ("merge-base", "--is-ancestor", ancestor, descendant),
        cwd=repo_root,
        label="commit-review:agent-commit-ancestor",
    )
    return result.returncode == 0


def _subjects(repo_root: Path, found: _AgentCommits) -> list[str]:
    lines = _items(
        repo_root,
        ("show", "--no-patch", "--no-show-signature", "-z", "--format=%h %s", *found.shas, "--"),
        "commit-review:agent-commit-subjects",
        end=_FIELD,
    )
    return [sha[:9] for sha in found.shas] if lines is None else lines


def _remember_subjects(repo_root: Path, subjects: Sequence[str]) -> None:
    path = repo_root / AGENT_COMMIT_SUBJECTS_PATH
    try:
        merged = list(_known_subjects(path))
        for line in subjects:
            entry = f"- {_readable(line, _MAX_SUBJECT_CHARS)}"
            if entry not in merged:
                merged.append(entry)
        write_text_if_changed(
            DEFAULT_FILE_BACKEND,
            path,
            _SUBJECTS_HEADER + "\n".join(merged) + "\n",
            prepare_write=lambda: DEFAULT_FILE_BACKEND.mkdir(
                path.parent, parents=True, exist_ok=True
            ),
        )
    except (OSError, UnicodeError) as exc:
        logger.warning("Could not keep the subjects of the agents' own commits: {}", exc)


def _known_subjects(path: Path) -> Sequence[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ()
    return tuple(line for line in text.split("\n") if line.startswith("- "))


__all__ = [
    "AGENT_COMMIT_SUBJECTS_PATH",
    "AGENT_WORK_BASE_REF",
    "AGENT_WORK_STOPPED_REF",
    "FOLDED_AGENT_COMMITS_PREFIX",
    "commits_go_through_ralph",
    "fold_agent_commits",
    "fold_agent_commits_before_integration",
    "forget_agent_commit_subjects",
    "forget_agent_work",
    "mark_agent_work_started",
    "record_agent_work_stopped",
    "resume_agent_work",
]
