from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from ralph.git.agent_state import restore_untracked_agent_files
from ralph.git.commit_review import (
    stage_commit_changes_safely,
    untrack_engine_internal_files,
)
from ralph.git.merge import commit_merge_in_progress
from ralph.git.operations import (
    create_commit,
    get_head_sha,
    get_staged_files,
    has_uncommitted_changes,
    list_changed_paths,
)
from ralph.git.proposal_seal import diff_tree, rollback, seal_baseline, seal_pending
from ralph.git.rebase.rebase_continuation import continue_rebase_at
from ralph.git.subprocess_runner import run_git
from ralph.phases.commit_review import is_log_or_checkpoint_of_ralph
from ralph.pipeline.commit_executor import execute_commit_effect
from ralph.pipeline.effect_router import is_empty_commit_phase
from ralph.pipeline.effects import CommitEffect
from ralph.pipeline.events import PipelineEvent
from ralph.prompts.commit_evidence import GitCommitEvidenceSource
from ralph.prompts.commit_review import commit_review_diff
from tests._scenario_harness import capture_operator_lines

pytestmark = [pytest.mark.required_auto_integrate_e2e, pytest.mark.timeout_seconds(10)]

_TRACKED = {
    ".agent/settings.toml": "level = 1\n",
    ".agent/raw/old.log": "an engine log somebody committed\n",
}
_RALPH_LOGS = [".agent/raw/opencode-minimax.log", ".agent/tmp/mcp-server.log"]
_GATE_LOG = ".agent/publication_gate/output.log"


def _write(root: Path, name: str, text: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")


@pytest.fixture
def project(tmp_git_repo: Path) -> Path:
    _git(tmp_git_repo, "config", "core.excludesFile", os.devnull)
    _write(tmp_git_repo, ".git/info/exclude", "")
    for name, text in _TRACKED.items():
        _write(tmp_git_repo, name, text)
    _write(tmp_git_repo, "app.py", "print('hello')\n")
    _git(tmp_git_repo, "add", "--force", ".agent", "app.py")
    _git(tmp_git_repo, "commit", "-m", "track two agent files")
    return tmp_git_repo


def _git(root: Path, *args: str) -> str:
    result = run_git(args, cwd=root, label="git-test")
    if result.returncode:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


def _agent_files_in(root: Path, commit: str) -> dict[str, str]:
    names = _git(root, "ls-tree", "-r", "--name-only", commit, "--", ".agent").splitlines()
    return {name: _git(root, "show", f"{commit}:{name}") + "\n" for name in names}


def _changed(root: Path) -> None:
    _write(root, ".agent/settings.toml", "level = 2\n")


def _deleted(root: Path) -> None:
    (root / ".agent/settings.toml").unlink()


def _staged_change(root: Path) -> None:
    _changed(root)
    _git(root, "add", "--force", ".agent/settings.toml")


def _staged_deletion(root: Path) -> None:
    _git(root, "rm", "--quiet", ".agent/settings.toml")


def _forced_gate_log(root: Path) -> None:
    _write(root, _GATE_LOG, "a private gate log\n")
    _git(root, "add", "--force", _GATE_LOG)


def _unchanged(root: Path) -> None:
    del root


_every_state = pytest.mark.parametrize(
    "disturb",
    [_unchanged, _changed, _deleted, _staged_change, _staged_deletion, _forced_gate_log],
)


_staged_states = pytest.mark.parametrize("disturb", [_staged_change, _forced_gate_log])


def _message(root: Path, files: tuple[str, ...] = ()) -> str:
    listed = [f"- [F{index}] {name}" for index, name in enumerate(files, 1)]
    lines = [
        "---",
        "type: commit",
        "subject: feat: good change",
        "---",
        *(["## Files", *listed] if listed else []),
        "",
    ]
    _write(root, ".agent/artifacts/commit_message.md", "\n".join(lines))
    return str(root / ".agent/artifacts/commit_message.md")


def _worktree_copy(root: Path) -> str | None:
    path = root / ".agent/settings.toml"
    return path.read_text(encoding="utf-8") if path.exists() else None


@_every_state
def test_a_reviewed_commit_goes_through_and_leaves_the_agent_files_alone(
    project: Path, disturb: Callable[[Path], None]
) -> None:
    _write(project, "app.py", "print('changed')\n")
    disturb(project)
    copy = _worktree_copy(project)
    untrack_engine_internal_files(project, is_log_or_checkpoint_of_ralph)

    seal = seal_pending(project, "run", 1)
    assert [entry.path for entry in diff_tree(project, seal.ref)] == ["app.py"]
    shown = commit_review_diff(project, seal.ref)
    assert "app.py" in shown
    assert ".agent" not in shown
    event = execute_commit_effect(
        CommitEffect(
            message_file=_message(project),
            expected_tree_sha=seal.tree_sha,
            approved_base_sha=seal.base_sha,
            require_approved_tree=True,
        ),
        project,
    )

    assert event == PipelineEvent.COMMIT_SUCCESS
    assert _git(project, "show", "--name-only", "--format=", "HEAD").split() == ["app.py"]
    assert _agent_files_in(project, "HEAD") == _TRACKED
    assert _worktree_copy(project) == copy
    assert not has_uncommitted_changes(project)


@_staged_states
def test_an_unreviewed_commit_leaves_the_agent_files_alone(
    project: Path, disturb: Callable[[Path], None]
) -> None:
    _write(project, "app.py", "print('changed')\n")
    disturb(project)

    stage_commit_changes_safely(project)
    create_commit(str(project), "feat: work", expected_head=get_head_sha(project))

    assert _git(project, "show", "--name-only", "--format=", "HEAD").split() == ["app.py"]
    assert _agent_files_in(project, "HEAD") == _TRACKED


@_staged_states
def test_a_commit_of_named_files_leaves_the_agent_files_alone(
    project: Path, disturb: Callable[[Path], None]
) -> None:
    _write(project, "app.py", "print('changed')\n")
    disturb(project)

    event = execute_commit_effect(
        CommitEffect(message_file=_message(project, ("app.py",))), project
    )

    assert event == PipelineEvent.COMMIT_SUCCESS
    assert _git(project, "show", "--name-only", "--format=", "HEAD").split() == ["app.py"]
    assert _agent_files_in(project, "HEAD") == _TRACKED


@_staged_states
def test_a_change_in_the_agent_directory_alone_is_no_work_to_commit(
    project: Path, disturb: Callable[[Path], None]
) -> None:
    disturb(project)

    assert not has_uncommitted_changes(project)
    assert list_changed_paths(project) == []
    assert get_staged_files(project) == []
    assert is_empty_commit_phase(project) is True
    assert GitCommitEvidenceSource().commit_generation_diff(project) == ""


@pytest.mark.parametrize("ignored", [True, False])
def test_only_logs_that_ralph_writes_leave_the_project(project: Path, *, ignored: bool) -> None:
    kept = [
        ".agent/PLAN.md",
        ".agent/artifacts/spec.md",
        ".agent/mcp.toml",
        ".agent/raw/fixture.log",
        ".agent/state.db",
        ".agent/tmp/notes.md",
        ".agent/workers/guide.md",
    ]
    for name in [*kept, *_RALPH_LOGS]:
        _write(project, name, "tracked\n")
    _git(project, "add", "--force", ".agent")
    _git(project, "commit", "--quiet", "-m", "track more agent files")
    if ignored:
        _write(project, ".git/info/exclude", ".agent/\n")
    _write(project, "app.py", "print('changed')\n")
    untrack_engine_internal_files(project, is_log_or_checkpoint_of_ralph)

    seal = seal_pending(project, "run", 1)
    event = execute_commit_effect(
        CommitEffect(
            message_file=_message(project),
            expected_tree_sha=seal.tree_sha,
            approved_base_sha=seal.base_sha,
            require_approved_tree=True,
        ),
        project,
    )

    assert event == PipelineEvent.COMMIT_SUCCESS
    left = sorted([*_TRACKED, *kept, *([] if ignored else _RALPH_LOGS)])
    assert list(_agent_files_in(project, "HEAD")) == left
    assert all((project / name).exists() for name in [*kept, *_RALPH_LOGS])


def _status(root: Path) -> list[str]:
    return _git(root, "status", "--porcelain", "--untracked-files=no").splitlines()


def test_a_stop_after_the_untracking_leaves_the_files_of_the_project_tracked(
    project: Path,
) -> None:
    logs = [*_RALPH_LOGS, "checkpoint.json"]
    for name in [".agent/PLAN.md", ".agent/mcp.toml", *logs]:
        _write(project, name, "tracked\n")
    _git(project, "add", "--force", "--all")
    _git(project, "commit", "--quiet", "-m", "track more agent files")
    _write(project, ".agent/PLAN.md", "edited\n")
    _write(project, ".agent/raw/claude.log", "staged by the user\n")
    _git(project, "add", "--force", ".agent/raw/claude.log")

    untrack_engine_internal_files(project, is_log_or_checkpoint_of_ralph)
    assert _status(project) == [
        "M .agent/PLAN.md",
        "A  .agent/raw/claude.log",
        *(f"D  {name}" for name in logs),
    ]
    with capture_operator_lines() as lines:
        restore_untracked_agent_files(project)

    assert _status(project) == ["M .agent/PLAN.md", "A  .agent/raw/claude.log"]
    assert len(lines) == 1
    assert "git rm --cached" in lines[0].content
    assert all(name in lines[0].content for name in logs)


def test_only_what_an_interrupted_review_untracked_is_tracked_again(project: Path) -> None:
    _staged_deletion(project)
    _git(project, "rm", "--quiet", "--cached", "app.py")
    before = _status(project)

    with capture_operator_lines() as lines:
        restore_untracked_agent_files(project)

    assert _status(project) == before
    assert list(lines) == []


def test_a_reviewed_commit_on_a_base_that_moved_takes_its_agent_files(project: Path) -> None:
    trunk = _git(project, "branch", "--show-current")
    _git(project, "switch", "--quiet", "--create", "other")
    _write(project, ".agent/settings.toml", "level = 7\n")
    _git(project, "commit", "--quiet", "-am", "other work")
    _git(project, "switch", "--quiet", trunk)
    _write(project, "app.py", "print('changed')\n")
    seal = seal_pending(project, "run", 1)
    _git(project, "merge", "--quiet", "--ff-only", "other")
    _write(project, ".agent/settings.toml", "level = 3\n")

    event = execute_commit_effect(
        CommitEffect(
            message_file=_message(project),
            expected_tree_sha=seal.tree_sha,
            approved_base_sha=seal.base_sha,
            require_approved_tree=True,
        ),
        project,
    )

    assert event == PipelineEvent.COMMIT_SUCCESS
    assert _git(project, "show", "--name-only", "--format=", "HEAD").split() == ["app.py"]
    assert _agent_files_in(project, "HEAD") == {**_TRACKED, ".agent/settings.toml": "level = 7\n"}


def test_a_first_commit_holds_no_agent_file(tmp_path: Path) -> None:
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "config", "core.excludesFile", os.devnull)
    _write(tmp_path, "app.py", "print('hello')\n")
    _forced_gate_log(tmp_path)

    seal = seal_pending(tmp_path, "run", 1)
    stage_commit_changes_safely(tmp_path)

    assert _git(tmp_path, "ls-tree", "-r", "--name-only", seal.tree_sha) == "app.py"
    assert _git(tmp_path, "write-tree") == seal.tree_sha


def test_a_rollback_to_the_start_of_the_run_keeps_the_changed_agent_file(project: Path) -> None:
    _write(project, "app.py", "print('before the run')\n")
    _changed(project)
    baseline = seal_baseline(project, "run")
    assert baseline is not None
    _write(project, "app.py", "print('rejected')\n")
    seal = seal_pending(project, "run", 1)

    rollback(project, seal.ref, baseline_ref=baseline.ref)

    assert (project / "app.py").read_text(encoding="utf-8") == "print('before the run')\n"
    assert _worktree_copy(project) == "level = 2\n"


def _two_branches(project: Path) -> None:
    trunk = _git(project, "branch", "--show-current")
    _git(project, "switch", "--quiet", "--create", "other")
    _write(project, "app.py", "print('other')\n")
    _write(project, ".agent/settings.toml", "level = 7\n")
    _write(project, ".agent/shared.toml", "new = true\n")
    _git(project, "add", "--force", "app.py", ".agent/settings.toml", ".agent/shared.toml")
    _git(project, "commit", "--quiet", "-m", "other work")
    _git(project, "switch", "--quiet", trunk)
    _write(project, "app.py", "print('ours')\n")
    _git(project, "commit", "--quiet", "-am", "our work")


_MERGED = {**_TRACKED, ".agent/settings.toml": "level = 7\n", ".agent/shared.toml": "new = true\n"}


def _resolve_with_a_forced_gate_log(project: Path) -> None:
    _write(project, "app.py", "print('both')\n")
    _git(project, "add", "app.py")
    _forced_gate_log(project)


def test_a_merge_commit_takes_the_agent_files_of_both_sides_but_no_gate_log(
    project: Path,
) -> None:
    _two_branches(project)
    with pytest.raises(AssertionError):
        _git(project, "merge", "other")
    _resolve_with_a_forced_gate_log(project)

    assert commit_merge_in_progress(project)

    assert _agent_files_in(project, "HEAD") == _MERGED
    assert (project / _GATE_LOG).exists()


def test_a_replayed_commit_takes_the_agent_files_of_both_sides_but_no_gate_log(
    project: Path,
) -> None:
    _two_branches(project)
    with pytest.raises(AssertionError):
        _git(project, "rebase", "other")
    _resolve_with_a_forced_gate_log(project)

    continue_rebase_at(project)

    assert _agent_files_in(project, "HEAD") == _MERGED
    assert (project / _GATE_LOG).exists()
