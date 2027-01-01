from __future__ import annotations

import subprocess
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from ralph.pipeline import run_loop
from ralph.pipeline.state import PipelineState
from ralph.policy.models import PhaseDefinition, PhaseTransition, PipelinePolicy
from tests._planning_start import planning_context

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _commit(root: Path, name: str, content: str) -> None:
    (root / name).write_text(content, encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "--quiet", "-m", name)


@pytest.fixture
def folder(tmp_git_repo: Path) -> Path:
    _git(tmp_git_repo, "branch", "-M", "main")
    (tmp_git_repo / ".git" / "info" / "exclude").write_text(".agent/\nrun/\n", encoding="utf-8")
    _commit(tmp_git_repo, "app.txt", "base\n")
    run = tmp_git_repo / "run"
    _git(tmp_git_repo, "worktree", "add", "--quiet", "-b", "feature", str(run))
    return run


def _policy() -> PipelinePolicy:
    return PipelinePolicy(
        entry_phase="planning",
        phases={
            "planning": PhaseDefinition(
                drain="planning", transitions=PhaseTransition(on_success="complete")
            ),
            "tidy": PhaseDefinition(
                drain="commit",
                role="commit_review",
                transitions=PhaseTransition(on_success="package"),
            ),
            "package": PhaseDefinition(
                drain="commit", role="commit", transitions=PhaseTransition(on_success="complete")
            ),
        },
    )


def _context(folder: Path, slept: list[float]) -> run_loop.LoopContext:
    context = planning_context(folder)
    bundle = context.policy_bundle.model_copy(update={"pipeline": _policy()})
    return replace(context, policy_bundle=bundle, sleep=slept.append)


def _after_a_commit_that_left_work_behind(context: run_loop.LoopContext) -> PipelineState:
    committing = PipelineState(phase="package", integration_commit_resume_phase="planning")
    resumed = run_loop.resume_planning_after_commit(
        committing.copy_with(phase="complete"), context, committing
    )
    assert isinstance(resumed, PipelineState)
    return resumed


@pytest.mark.parametrize("own_commit", [False, True])
def test_work_a_commit_leaves_behind_opens_no_second_commit_pass(
    folder: Path, monkeypatch: pytest.MonkeyPatch, *, own_commit: bool
) -> None:
    if own_commit:
        _commit(folder, "mine.txt", "mine\n")
    _commit(folder.parent, "app.txt", "landed\n")
    (folder / "app.txt").write_text("left behind\n", encoding="utf-8")
    slept: list[float] = []
    said: list[str] = []
    monkeypatch.setattr(
        run_loop, "emit_integration_warn_line", lambda _display, line: said.append(line)
    )
    context = _context(folder, slept)

    first, _ = run_loop.ensure_planning_in_sync(
        PipelineState(phase="planning"), context, "planning"
    )
    after_the_commit = run_loop.resume_planning_after_commit(
        first.copy_with(phase="complete"), context, first
    )
    assert isinstance(after_the_commit, PipelineState)
    planning, blocked = run_loop.ensure_planning_in_sync(after_the_commit, context, "planning")

    assert first.phase == "tidy"
    assert (planning.phase, blocked, slept) == ("planning", None, [])
    (line,) = (line for line in said if "uncommitted: app.txt." in line)
    assert "The next development round can settle it" in line
    assert "commit or discard it yourself" in line
    assert (folder / "app.txt").read_text(encoding="utf-8") == "left behind\n"


def _target_unknown(folder: Path) -> None:
    _git(folder, "update-ref", "-d", "refs/heads/main")


def _merge_open(folder: Path) -> None:
    git_dir = folder / _git(folder, "rev-parse", "--absolute-git-dir").strip()
    (git_dir / "MERGE_HEAD").write_text(_git(folder, "rev-parse", "main"), encoding="utf-8")


@pytest.mark.parametrize("prepare", [_target_unknown, _merge_open])
def test_planning_waits_with_leftover_work_while_the_state_of_the_branch_is_unclear(
    folder: Path, prepare: Callable[[Path], None]
) -> None:
    _commit(folder.parent, "app.txt", "landed\n")
    (folder / "app.txt").write_text("left behind\n", encoding="utf-8")
    prepare(folder)
    context = _context(folder, [])

    _planning, blocked = run_loop.ensure_planning_in_sync(
        _after_a_commit_that_left_work_behind(context), context, "planning"
    )

    assert blocked is not None
    assert (folder / "app.txt").read_text(encoding="utf-8") == "left behind\n"
