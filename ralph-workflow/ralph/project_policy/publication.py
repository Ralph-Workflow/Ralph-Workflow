from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final

from git import InvalidGitRepositoryError, NoSuchPathError, Repo

from ralph.git._dirty_paths import list_dirty_paths
from ralph.git.operations import create_commit
from ralph.git.secret_content import secret_labels
from ralph.git.subprocess_runner import run_git
from ralph.phases._commit_review_tripwires import is_recognized_secret_path
from ralph.project_policy import _auto_commit as policy_auto_commit
from ralph.project_policy.guard_downgrades import downgraded_guards
from ralph.project_policy.markers import (
    AGENTS_MD,
    CANONICAL_DIR,
    CLAUDE_MD,
    COMMAND_MARKER,
    FACT_MARKER,
)
from ralph.project_policy.open_points import record_round_commit
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.git.git_run_result import GitRunResult
    from ralph.workspace.scope import WorkspaceScope

AGENT_STATE_PREFIX: Final[str] = ".agent/"
_DIFF_FILE_HEADER: Final[str] = "+++ "
_ENFORCEMENT_CELL: Final[str] = "deterministic:"
_PATH_PUNCTUATION: Final[str] = "`'\"()[],;|"
_RUN_TIME_SEED_REMEDY: Final[str] = (
    "commit review rejects it, so use an example value from the AWS documentation "
    "(AKIAIOSFODNN7EXAMPLE) or assemble a credential-shaped test value at run time; if the "
    "value was already there before your edit, revert your edit to this file and leave the value"
)


def _read(root: Path, path: str) -> str:
    try:
        return (root / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _files_the_corpus_enforces_with(root: Path) -> frozenset[str]:
    lines = [
        line
        for doc in sorted((root / CANONICAL_DIR).glob("*"))
        for line in _read(root, doc.relative_to(root).as_posix()).splitlines()
        if line.startswith((COMMAND_MARKER, FACT_MARKER)) or _ENFORCEMENT_CELL in line
    ]
    named = {
        token.rstrip(f"{_PATH_PUNCTUATION}.").lstrip(_PATH_PUNCTUATION).removeprefix("./")
        for line in lines
        for token in line.replace("=", " ").split()
    }
    return frozenset(
        path
        for path in named
        if path and not path.startswith(CANONICAL_DIR) and (root / path).is_file()
    )


def _listed_paths(result: GitRunResult) -> frozenset[str]:
    if result.returncode != 0:
        raise RuntimeError(f"git could not list the changed files: {result.stderr.strip()}")
    return frozenset(path for path in result.stdout.split("\0") if path)


def _changed_from_head(root: Path) -> frozenset[str]:
    if _has_no_commit_yet(root):
        return frozenset()
    tracked = run_git(
        ("diff", "--name-only", "--no-renames", "-z", "HEAD", "--"),
        cwd=root,
        label="policy-round:changed-from-head",
    )
    untracked = run_git(
        ("ls-files", "--others", "--exclude-standard", "-z"),
        cwd=root,
        label="policy-round:untracked",
    )
    return frozenset(
        path
        for path in _listed_paths(tracked) | _listed_paths(untracked)
        if not path.startswith(AGENT_STATE_PREFIX)
    )


def _diff_from_head(root: Path, paths: Sequence[str]) -> str:
    result = run_git(
        ("--literal-pathspecs", "diff", "-U0", "--no-color", "--no-ext-diff", "HEAD", "--", *paths),
        cwd=root,
        label="policy-round:guard-downgrade-diff",
    )
    return result.stdout if result.returncode == 0 else ""


def _guard_downgrades(root: Path, changed: Sequence[str]) -> tuple[str, ...]:
    corpus = [path for path in changed if path.startswith(CANONICAL_DIR)]
    return downgraded_guards(_diff_from_head(root, corpus)) if corpus else ()


def _wires_a_guard_rail(root: Path, path: str, guard_rails: frozenset[str]) -> bool:
    if is_recognized_secret_path(path):
        return False
    return path in guard_rails or any(
        line.startswith("+")
        and not line.startswith(_DIFF_FILE_HEADER)
        and any(guard in line for guard in guard_rails)
        for line in _diff_from_head(root, (path,)).splitlines()
    )


def uncommitted_wiring_report(
    scope: WorkspaceScope, user_owned: frozenset[str], recorded: frozenset[str] = frozenset()
) -> str:
    root = Path(scope.root)
    left = sorted(_changed_from_head(root) & user_owned)
    if not left:
        return ""
    rewritten = [path for path in left if path in recorded]
    left = [path for path in left if path not in recorded]
    docs = [path for path in left if path.startswith(CANONICAL_DIR)]
    guard_rails = _files_the_corpus_enforces_with(root)
    wiring = [
        path for path in left if path not in docs and _wires_a_guard_rail(root, path, guard_rails)
    ]
    report: list[str] = []
    if rewritten:
        report += [
            "project-policy-readiness: a remediation round wrote these files, but they have "
            "changed since Ralph Workflow recorded them, so it left them alone and any policy it "
            "commits lands without them. Review them and commit them:",
            *(f"  - {path}" for path in rewritten),
        ]
    if wiring:
        report += [
            "project-policy-readiness: the policy docs rely on these uncommitted files. Ralph "
            "Workflow has no record of writing them, so it left them alone, and the guard rails "
            "that need them are not in force in any other checkout. Review them and commit them, "
            "or let the next development commit include them; if one is private, take its name "
            "out of the policy docs instead:",
            *(f"  - {path}" for path in wiring),
        ]
    if docs:
        report += [
            "project-policy-readiness: these policy docs have uncommitted changes that Ralph "
            "Workflow has no record of writing, so any guard rails it commits land without them. "
            "Review the docs and commit them:",
            *(f"  - {path}" for path in docs),
        ]
    return "\n".join(report)


def _secrets(root: Path, changed: Sequence[str]) -> tuple[str, ...]:
    reasons: list[str] = []
    for path in changed:
        if not (root / path).is_file():
            continue
        if is_recognized_secret_path(path):
            reasons.append(f"{path}: the file name marks a secret, which is never committed")
            continue
        content = _read(root, path)
        reasons.extend(
            f"{path}: contains a value shaped like a {label}; {_RUN_TIME_SEED_REMEDY}"
            for label in secret_labels(content)
        )
    return tuple(reasons)


def _has_no_commit_yet(root: Path) -> bool:
    try:
        with Repo(root) as repo:
            return not repo.head.is_valid()
    except (InvalidGitRepositoryError, NoSuchPathError):
        return True


def publish_policy_work(
    scope: WorkspaceScope, user_owned: frozenset[str] | None
) -> tuple[str, ...]:
    root = Path(scope.root)
    kept = user_owned or frozenset()
    changed = sorted(_changed_from_head(root) - kept)
    if not changed:
        return ()
    refusals = [*_guard_downgrades(root, changed), *_secrets(root, changed)]
    if refusals:
        return tuple(refusals)
    sha = policy_auto_commit.commit_policy_updates(
        root,
        create_commit,
        pre_run_dirty=list_dirty_paths(root).difference(changed),
        guard_rails=tuple(
            path
            for path in changed
            if not path.startswith(CANONICAL_DIR) and path not in {AGENTS_MD, CLAUDE_MD}
        ),
    )
    if sha is not None:
        record_round_commit(FsWorkspace(root), sha)
    return ()


def refusal_report(refusals: Sequence[str]) -> str:
    return "\n".join(
        (
            "project-policy-readiness: the policy corpus and its guard rails were NOT committed; "
            "all of them stay in the working tree, and Ralph Workflow retries the commit after "
            "the next remediation round or at the next run:",
            *(f"  - {reason}" for reason in refusals),
        )
    )


__all__ = [
    "AGENT_STATE_PREFIX",
    "publish_policy_work",
    "refusal_report",
    "uncommitted_wiring_report",
]
