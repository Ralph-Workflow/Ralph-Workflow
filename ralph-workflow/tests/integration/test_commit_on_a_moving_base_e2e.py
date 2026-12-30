from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from git import Repo
from loguru import logger

from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.git import operations
from ralph.git.operations import create_commit, stage_all
from ralph.git.proposal_seal import seal_pending
from ralph.mcp.artifacts.commit_message import COMMIT_MESSAGE_ARTIFACT
from ralph.phases.commit_review import CommitReviewApproved
from ralph.pipeline import commit_executor, run_loop, runner
from ralph.pipeline.effects import CommitEffect, Effect, EmptyCommitEffect, InvokeAgentEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ralph.git.subprocess_runner import GitRunOptions, GitRunResult

pytestmark = [
    pytest.mark.timeout_seconds(15),
    pytest.mark.required_auto_integrate_e2e,
    pytest.mark.subprocess_e2e,
]

_POLICY = load_policy(Path(runner.__file__).parents[1] / "policy" / "defaults")
_REVIEW = "development_commit_review"


def _land(root: Path, name: str, *, update_files: bool = True) -> str:
    repo = Repo(root)
    index = root / ".git" / "landing_index"
    with repo.git.custom_environment(GIT_INDEX_FILE=str(index)):
        repo.git.read_tree("HEAD")
        source = root / ".git" / "landing_file"
        source.write_text("landed = True\n", encoding="utf-8")
        blob = repo.git.hash_object("-w", str(source))
        repo.git.update_index("--add", "--cacheinfo", f"100644,{blob},{name}")
        tree = repo.git.write_tree()
    landed = str(repo.git.commit_tree(tree, "-p", "HEAD", "-m", "feat: another run lands"))
    if update_files:
        repo.git.merge("--ff-only", "-q", landed)
    else:
        repo.git.reset("--soft", landed)
    return landed


def _land_before_the_swap(
    monkeypatch: pytest.MonkeyPatch, land: Callable[[int], object], *, times: int
) -> None:
    run_git = operations.run_git
    swaps: list[int] = []

    def _run_git(
        args: Sequence[str], *, cwd: Path, label: str, options: GitRunOptions | None = None
    ) -> GitRunResult:
        if label == "git-update-ref-cas":
            swaps.append(len(swaps))
            if len(swaps) <= times:
                land(len(swaps))
        return run_git(args, cwd=cwd, label=label, options=options)

    monkeypatch.setattr(operations, "run_git", _run_git)


def _seal(root: Path) -> CommitReviewApproved:
    seal = seal_pending(root, run_id="run-moving", iteration="0")
    return CommitReviewApproved(tree_sha=seal.tree_sha, base_sha=seal.base_sha)


def _write_message(root: Path) -> None:
    message = root / COMMIT_MESSAGE_ARTIFACT
    message.parent.mkdir(parents=True, exist_ok=True)
    message.write_text("---\ntype: commit\nsubject: feat: reviewed work\n---\n", encoding="utf-8")


def _run_from_the_approved_commit(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[int, list[str], PipelineState]:
    (root / "app.py").write_text("reviewed = True\n", encoding="utf-8")
    approval = _seal(root)
    phases: list[str] = []
    states: list[PipelineState] = []

    def _execute(effect: Effect, *_args: object, **_kwargs: object) -> object:
        if isinstance(effect, InvokeAgentEffect):
            phases.append(effect.phase)
            return PipelineEvent.AGENT_SUCCESS
        if isinstance(effect, CommitEffect):
            return runner.execute_commit_effect(effect, create_commit, stage_all, root)
        assert isinstance(effect, EmptyCommitEffect)
        return (
            PipelineEvent.AGENT_SUCCESS
            if effect.phase_role == "commit_review"
            else PipelineEvent.COMMIT_SUCCESS
        )

    def _event(*, effect: InvokeAgentEffect, **_kwargs: object) -> object:
        if effect.phase.endswith("_commit"):
            _write_message(root)
        return _seal(root) if effect.phase == _REVIEW else PipelineEvent.AGENT_SUCCESS

    def _nothing(*_args: object, **_kwargs: object) -> str:
        return "noop"

    def _settled(*_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(dispatch_allowed=True)

    monkeypatch.setattr(runner, "resolve_workspace_scope", lambda: WorkspaceScope(root))
    monkeypatch.setattr(runner, "load_policy_or_die", lambda _path: _POLICY)
    monkeypatch.setattr(runner, "materialize_prepared_prompt", _nothing)
    monkeypatch.setattr(runner, "materialize_prompt_for_phase", _nothing)
    monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", _nothing)
    monkeypatch.setattr(runner, "inspect_integration_resolution", _settled)
    monkeypatch.setattr(run_loop, "inspect_integration_resolution", _settled)
    monkeypatch.setattr(runner, "execute_effect", _execute)
    monkeypatch.setattr(runner, "execute_effect_with_optional_display", _execute)
    monkeypatch.setattr(runner, "phase_event_after_agent_run", _event)
    monkeypatch.setattr(runner.ckpt, "save", lambda state, *_a, **_k: states.append(state))
    code = runner.run(
        UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}}),
        initial_state=PipelineState(
            phase="development_commit",
            approved_tree_sha=approval.tree_sha,
            approved_base_sha=approval.base_sha,
            commit_approval_required=True,
        ),
        verbosity=Verbosity.QUIET,
        counter_overrides={"iteration": 1},
    )
    return code, phases, states[-1]


def _subjects(root: Path) -> list[str]:
    return str(Repo(root).git.log("--format=%s")).splitlines()


def _paths_of_head(root: Path) -> list[str]:
    return str(Repo(root).git.show("--name-only", "--format=", "HEAD")).splitlines()


def test_a_branch_that_moves_during_the_commit_does_not_end_the_run(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _land_before_the_swap(monkeypatch, lambda _: _land(tmp_git_repo, "landed.py"), times=1)

    code, phases, last = _run_from_the_approved_commit(tmp_git_repo, monkeypatch)

    assert (code, last.phase) == (0, "complete")
    assert _REVIEW not in phases
    assert _subjects(tmp_git_repo) == [
        "feat: reviewed work",
        "feat: another run lands",
        "initial commit",
    ]
    assert _paths_of_head(tmp_git_repo) == ["app.py"]


def test_a_branch_that_keeps_moving_sends_the_work_back_to_review(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines: list[str] = []
    sink = logger.add(lines.append, level="ERROR", format="{message}")
    tries = commit_executor.MAX_TRIES_ON_A_MOVING_BASE
    _land_before_the_swap(monkeypatch, lambda n: _land(tmp_git_repo, f"landed{n}.py"), times=tries)

    try:
        code, phases, last = _run_from_the_approved_commit(tmp_git_repo, monkeypatch)
    finally:
        logger.remove(sink)

    assert (code, last.phase) == (0, "complete")
    assert phases.count(_REVIEW) == 1
    assert _subjects(tmp_git_repo).count("feat: reviewed work") == 1
    assert _paths_of_head(tmp_git_repo) == ["app.py"]
    assert f"the branch moved during each of {tries} commit tries; nothing was committed" in (
        "".join(lines)
    )


def _commit_once(root: Path, monkeypatch: pytest.MonkeyPatch, land: Callable[[int], object]) -> str:
    (root / "app.py").write_text("reviewed = True\n", encoding="utf-8")
    approval = _seal(root)
    _write_message(root)
    _land_before_the_swap(monkeypatch, land, times=1)
    effect = CommitEffect(
        message_file=str(root / COMMIT_MESSAGE_ARTIFACT),
        expected_tree_sha=approval.tree_sha,
        approved_base_sha=approval.base_sha,
        require_approved_tree=True,
    )
    assert commit_executor.execute_commit_effect(effect, root) == PipelineEvent.COMMIT_FAILURE
    return commit_executor.get_last_commit_error() or ""


@pytest.mark.parametrize("attack", ["an edit", "an undone landing"])
def test_the_next_try_refuses_what_was_not_approved(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch, attack: str
) -> None:
    def _attack(_: int) -> None:
        _land(tmp_git_repo, "landed.py", update_files=attack == "an edit")
        if attack == "an edit":
            (tmp_git_repo / "app.py").write_text("reviewed = False\n", encoding="utf-8")

    error = _commit_once(tmp_git_repo, monkeypatch, _attack)

    assert commit_executor.COMMIT_TREE_SHA_MISMATCH_CODE in error
    assert _subjects(tmp_git_repo) == ["feat: another run lands", "initial commit"]


def test_a_commit_that_is_already_on_the_branch_is_not_made_twice(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _publish(_: int) -> None:
        repo = Repo(tmp_git_repo)
        tree = repo.git.write_tree()
        same = repo.git.commit_tree(tree, "-p", "HEAD", "-m", "feat: reviewed work")
        repo.git.update_ref("HEAD", same)

    error = _commit_once(tmp_git_repo, monkeypatch, _publish)

    assert commit_executor.COMMIT_TREE_SHA_MISMATCH_CODE in error
    assert _subjects(tmp_git_repo) == ["feat: reviewed work", "initial commit"]
