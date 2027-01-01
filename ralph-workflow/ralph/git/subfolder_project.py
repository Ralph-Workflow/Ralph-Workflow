from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.git._own_repository import folder_with_git
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.onboarding import PROMPT_FILE

if TYPE_CHECKING:
    from pathlib import Path

_OPTIONS: Final = GitRunOptions(timeout=5.0, undecodable="surrogateescape")
_ANY_COMMIT_BUT_RALPHS: Final = ("rev-list", "--max-count=1", "--exclude=refs/ralph*", "--all")


def why_a_project_cannot_run_in(folder: Path) -> str:
    project = folder.resolve()
    top = folder_with_git(project)
    if top is None:
        return ""
    if top != project:
        return (
            f"{project} is a subfolder of the git repository {top}. Ralph Workflow does not "
            "support a project in a subfolder yet, because it could not commit the work. Either "
            f"run it in {top}: move {PROMPT_FILE} and .agent/ralph-workflow.toml there if "
            f"{project} has them. Or make {project} a git repository or worktree of its own"
        )
    around = folder_with_git(project.parent)
    if around is None or not _is_an_empty_repository_over_files_of(around, project):
        return ""
    return (
        f"{project} is a git repository without any commit, but its files belong to the git "
        f"repository {around}. An earlier version of Ralph Workflow probably created it by "
        f"mistake, and work committed there would not be in {around}. Look at it with "
        f"`git -C {project} log --all --oneline`: if it lists nothing but seals of Ralph Workflow, "
        f"delete {project / '.git'} and run Ralph Workflow in {around}. If {project} is meant to "
        "be a repository of its own, make a first commit there"
    )


def _is_an_empty_repository_over_files_of(around: Path, project: Path) -> bool:
    commits = _answer(project, *_ANY_COMMIT_BUT_RALPHS)
    if commits is None or commits:
        return False
    inside = f"{project.relative_to(around).as_posix()}/"
    tracked = _answer(around, "--literal-pathspecs", "ls-files", "-z", "--", inside)
    return any(name.startswith(inside) for name in (tracked or "").split("\0"))


def _answer(folder: Path, *args: str) -> str | None:
    try:
        answer = run_git(args, cwd=folder, label="git-subfolder-project", options=_OPTIONS)
    except GIT_CALL_FAILURES:
        return None
    return answer.stdout if answer.returncode == 0 else None


__all__ = ["why_a_project_cannot_run_in"]
