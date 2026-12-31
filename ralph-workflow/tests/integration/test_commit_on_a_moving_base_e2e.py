from __future__ import annotations

import errno
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from git import GitCommandError, Repo
from loguru import logger

from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.git import operations
from ralph.git.operations import create_commit, stage_all
from ralph.git.proposal_seal import DiffEntry, diff_tree, seal_pending
from ralph.git.proposal_seal_error import ProposalSealError
from ralph.mcp.artifacts.commit_message import COMMIT_MESSAGE_ARTIFACT
from ralph.phases import PhaseContext, commit_review
from ralph.phases.commit_review import (
    CommitReviewApproved,
    CommitReviewLoopback,
    CommitReviewRejected,
    handle_commit_review_phase,
)
from ralph.pipeline import commit_executor, effect_router, run_loop, runner
from ralph.pipeline.effects import CommitEffect, Effect, EmptyCommitEffect, InvokeAgentEffect
from ralph.pipeline.events import PhaseFailureEvent, PipelineEvent
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests.integration import test_commit_review_gate_e2e as gate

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
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pauses: list[float] | None = None,
    base_is_recorded: bool = True,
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
            approved_base_sha=approval.base_sha if base_is_recorded else None,
            commit_approval_required=True,
        ),
        _recovery_sleep=(pauses if pauses is not None else []).append,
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


def _fail_first(
    monkeypatch: pytest.MonkeyPatch, owner: object, name: str, error: Exception, *, times: int
) -> list[int]:
    original = getattr(owner, name)
    calls: list[int] = []

    def _call(*args: object, **kwargs: object) -> object:
        calls.append(len(calls))
        if len(calls) <= times:
            raise error
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, _call)
    return calls


def _always_land_after_the_approval(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    has_work = commit_executor.has_uncommitted_changes
    landed: list[str] = []

    def _has_work(repo_root: Path) -> bool:
        if not landed:
            landed.append(_land(root, "landed.py"))
        return has_work(repo_root)

    monkeypatch.setattr(commit_executor, "has_uncommitted_changes", _has_work)


_FULL_DISK = OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(GitCommandError(["git", "diff-tree"], 128, "fatal: passing"), id="git"),
        pytest.param(subprocess.TimeoutExpired(["git"], 30), id="timeout"),
        pytest.param(_FULL_DISK, id="full disk"),
        pytest.param(ProposalSealError("cannot read the proposal"), id="seal"),
    ],
)
def test_a_passing_error_is_retried_with_the_same_approval(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    _always_land_after_the_approval(tmp_git_repo, monkeypatch)
    calls = _fail_first(monkeypatch, commit_executor, "is_the_approved_change", error, times=1)
    pauses: list[float] = []

    code, phases, last = _run_from_the_approved_commit(tmp_git_repo, monkeypatch, pauses=pauses)

    assert (code, last.phase) == (0, "complete")
    assert (len(calls), pauses) == (2, [5.0])
    assert _REVIEW not in phases
    assert _subjects(tmp_git_repo).count("feat: reviewed work") == 1
    assert _paths_of_head(tmp_git_repo) == ["app.py"]


def test_an_error_that_stays_ends_the_run_with_its_cause_and_keeps_the_work(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _always_land_after_the_approval(tmp_git_repo, monkeypatch)
    calls = _fail_first(
        monkeypatch, commit_executor, "is_the_approved_change", _FULL_DISK, times=99
    )
    pauses: list[float] = []

    code, _, last = _run_from_the_approved_commit(tmp_git_repo, monkeypatch, pauses=pauses)

    assert (code, last.phase, last.previous_phase) == (1, "failed_terminal", "development_commit")
    assert (len(calls), pauses) == (4, [5.0, 10.0, 20.0])
    assert "No space left on device" in (last.last_error or "")
    assert "ralph --resume" in (last.last_error or "")
    assert str(Repo(tmp_git_repo).git.status("--short")) == "A  app.py"


def test_a_git_timeout_while_the_branch_is_updated_does_not_end_the_run(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _time_out(_: int) -> None:
        raise subprocess.TimeoutExpired(["git", "update-ref"], 30)

    _land_before_the_swap(monkeypatch, _time_out, times=1)

    code, _, last = _run_from_the_approved_commit(tmp_git_repo, monkeypatch)

    assert (code, last.phase) == (0, "complete")
    assert _subjects(tmp_git_repo) == ["feat: reviewed work", "initial commit"]


def test_a_programming_error_ends_the_run_at_once_with_its_type(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _break(_: int) -> None:
        raise AttributeError("no attribute 'staged'")

    _land_before_the_swap(monkeypatch, _break, times=99)
    pauses: list[float] = []

    code, phases, last = _run_from_the_approved_commit(tmp_git_repo, monkeypatch, pauses=pauses)

    assert (code, last.phase, pauses) == (1, "failed_terminal", [])
    assert _REVIEW not in phases
    assert "AttributeError: no attribute 'staged'" in (last.last_error or "")
    assert str(Repo(tmp_git_repo).git.status("--short")) == "A  app.py"


@pytest.mark.parametrize("cause", ["full disk", "corrupt repository"])
def test_work_that_cannot_be_inspected_ends_the_run_with_the_cause(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    def _inspect(root: Path) -> list[str]:
        if cause == "full disk":
            raise _FULL_DISK
        (root / ".git" / "index").write_bytes(b"not an index")
        return inspect(root)

    inspect = effect_router.list_changed_paths
    monkeypatch.setattr(effect_router, "list_changed_paths", _inspect)

    code, _, last = _run_from_the_approved_commit(tmp_git_repo, monkeypatch)

    expected = {
        "full disk": "OSError: [Errno 28] No space left on device",
        "corrupt repository": "index file smaller than expected",
    }
    assert (code, last.phase) == (1, "failed_terminal")
    assert "Unable to inspect effective commit work: " in (last.last_error or "")
    assert expected[cause] in (last.last_error or "")
    assert "above" not in (last.last_error or "")
    assert (tmp_git_repo / "app.py").read_text(encoding="utf-8") == "reviewed = True\n"


def test_a_moved_branch_without_a_recorded_base_goes_to_a_review_that_is_retried(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fail_first(
        monkeypatch, commit_review, "seal_pending", ProposalSealError("passing"), times=1
    )
    _land_before_the_swap(monkeypatch, lambda _: _land(tmp_git_repo, "landed.py"), times=1)
    pauses: list[float] = []

    code, phases, last = _run_from_the_approved_commit(
        tmp_git_repo, monkeypatch, pauses=pauses, base_is_recorded=False
    )

    assert (code, last.phase) == (0, "complete")
    assert (len(calls), pauses) == (2, [10.0])
    assert phases.count(_REVIEW) == 1
    subjects = _subjects(tmp_git_repo)
    assert subjects[0] == "feat: reviewed work"
    assert subjects.count("feat: reviewed work") == 1
    assert _paths_of_head(tmp_git_repo) == ["app.py"]
    assert Repo(tmp_git_repo).git.show("HEAD:landed.py") == "landed = True"


def _submit_review(checkout: Path, verdict: str, body: str) -> None:
    context = json.loads(
        (checkout / ".agent" / "tmp" / "commit_review_context.json").read_text(encoding="utf-8")
    )
    artifact = checkout / ".agent" / "artifacts" / "commit_review.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(
        f"---\ntype: commit_review\nverdict: {verdict}\ntree_sha: {context['tree_sha']}\n---\n"
        f"\n{body}\n",
        encoding="utf-8",
    )


def _finish_the_review(checkout: Path, effect: InvokeAgentEffect) -> object:
    context = PhaseContext.construct(
        workspace=FsWorkspace(checkout),
        registry=object(),
        chain_manager=object(),
        pipeline_policy=_POLICY.pipeline,
        artifacts_policy=_POLICY.artifacts,
        agents_policy=object(),
    )
    events = handle_commit_review_phase(effect, context)
    assert len(events) == 1
    return events[0]


@pytest.mark.parametrize(
    ("verdict", "body", "decided"),
    [
        ("approve", "## Actions\n", CommitReviewApproved),
        (
            "reject",
            "## Actions\n\n## Reason\n\n- [RS-1] app.py is destroyed.",
            CommitReviewRejected,
        ),
    ],
)
def test_a_verdict_counts_when_only_the_base_moved_under_the_reviewed_change(
    tmp_path: Path,
    verdict: str,
    body: str,
    decided: type[object],
) -> None:
    checkout, main_root, main = gate._checkout_beside_main(tmp_path, gate._init_repo)
    gate._write(checkout, {"app.py": "print('reviewed')"})
    effect = gate._start_a_review(checkout)
    _submit_review(checkout, verdict, body)
    gate._land(main_root, main, {"landed.py": "landed = True\n"})
    gate._catch_up(checkout, main)

    event = _finish_the_review(checkout, effect)

    assert isinstance(event, decided)
    if isinstance(event, CommitReviewApproved):
        assert event.base_sha == main.head.commit.hexsha


def test_the_actions_of_a_verdict_on_a_moved_base_hit_only_the_reviewed_files(
    tmp_path: Path,
) -> None:
    checkout, main_root, main = gate._checkout_beside_main(tmp_path, gate._init_repo)
    gate._write(checkout, {"app.py": "print('reviewed')", "mine.bak": "mine", "mine.trace": "mine"})
    effect = gate._start_a_review(checkout)
    _submit_review(
        checkout,
        "approve",
        "## Actions\n\n- [A-1] delete_file | mine.bak\n- [A-2] add_to_gitignore | *.trace\n",
    )
    gate._land(main_root, main, {"theirs.bak": "theirs", "theirs.trace": "theirs"})
    gate._catch_up(checkout, main)

    event = _finish_the_review(checkout, effect)

    assert isinstance(event, CommitReviewApproved)
    assert not (checkout / "mine.bak").exists()
    approved = {entry.path: entry.status for entry in _proposed(checkout, event)}
    assert approved == {"app.py": "M", ".gitignore": "M"}


def _proposed(root: Path, event: CommitReviewApproved) -> list[DiffEntry]:
    assert event.base_sha is not None
    return diff_tree(root, event.tree_sha, base=event.base_sha)


@pytest.mark.parametrize(
    "unreviewed",
    [{"extra.py": "extra = True\n"}, {"app.py": "print('changed')"}, {"landed.py": "undone\n"}],
    ids=["a new file", "a reviewed file", "a landed file"],
)
def test_a_verdict_is_stale_when_the_change_itself_moved_on(
    tmp_path: Path, unreviewed: dict[str, str]
) -> None:
    checkout, main_root, main = gate._checkout_beside_main(tmp_path, gate._init_repo)
    gate._write(checkout, {"app.py": "print('reviewed')"})
    effect = gate._start_a_review(checkout)
    _submit_review(checkout, "approve", "## Actions\n\n- [A-1] add_to_gitignore | *.trace\n")
    gate._land(main_root, main, {"landed.py": "landed = True\n"})
    gate._catch_up(checkout, main)
    gate._write(checkout, unreviewed)

    event = _finish_the_review(checkout, effect)

    assert isinstance(event, CommitReviewLoopback)
    assert "Stale commit review" in event.hint
    ignored = checkout / ".gitignore"
    assert not ignored.exists() or "*.trace" not in ignored.read_text(encoding="utf-8")


def _start_the_review_of_one_run(checkout: Path) -> InvokeAgentEffect:
    effect = effect_router.determine_effect_from_policy(
        PipelineState(phase=_REVIEW, run_id="one-run"), _POLICY, WorkspaceScope(checkout)
    )
    assert isinstance(effect, InvokeAgentEffect)
    return effect


def _review_until_the_branch_moved_without_the_files(
    tmp_path: Path,
) -> tuple[Path, Repo, InvokeAgentEffect]:
    _, checkout, _ = gate._checkout_beside_main(tmp_path, gate._init_repo)
    gate._write(checkout, {"app.py": "print('reviewed')"})
    effect = _start_the_review_of_one_run(checkout)
    _submit_review(checkout, "approve", "## Actions\n")
    _land(checkout, "app.py", update_files=False)
    return checkout, Repo(checkout), effect


def test_a_verdict_does_not_count_when_the_change_now_undoes_a_landing(tmp_path: Path) -> None:
    checkout, repo, effect = _review_until_the_branch_moved_without_the_files(tmp_path)

    event = _finish_the_review(checkout, effect)

    assert isinstance(event, CommitReviewLoopback)
    assert repo.head.commit.hexsha in event.hint
    assert "may now undo changes" in event.hint


def test_a_branch_that_moves_again_during_the_repeated_review_goes_to_development(
    tmp_path: Path,
) -> None:
    checkout, _, effect = _review_until_the_branch_moved_without_the_files(tmp_path)
    assert isinstance(_finish_the_review(checkout, effect), CommitReviewLoopback)
    effect = _start_the_review_of_one_run(checkout)
    _submit_review(checkout, "approve", "## Actions\n")
    _land(checkout, ".gitignore", update_files=False)

    event = _finish_the_review(checkout, effect)

    assert isinstance(event, CommitReviewRejected)
    assert event.fixable_in_place
    assert "bring in what landed" in event.reason
    assert event.note == "the branch moved and the working copy was not updated"


@pytest.mark.parametrize("missing", ["the verdict", "the recorded base"])
def test_the_base_of_a_verdict_is_the_one_its_prompt_showed(tmp_path: Path, missing: str) -> None:
    _, checkout, _ = gate._checkout_beside_main(tmp_path, gate._init_repo)
    gate._write(checkout, {"app.py": "print('reviewed')"})
    effect = gate._start_a_review(checkout)
    if missing == "the recorded base":
        _submit_review(checkout, "approve", "## Actions\n")
        context = checkout / ".agent" / "tmp" / "commit_review_context.json"
        recorded = json.loads(context.read_text(encoding="utf-8"))
        del recorded["base_sha"]
        context.write_text(json.dumps(recorded), encoding="utf-8")
    else:
        _land(checkout, "app.py", update_files=False)
        assert isinstance(_finish_the_review(checkout, effect), PhaseFailureEvent)
        _submit_review(checkout, "approve", "## Actions\n")

    assert isinstance(_finish_the_review(checkout, effect), CommitReviewLoopback)
