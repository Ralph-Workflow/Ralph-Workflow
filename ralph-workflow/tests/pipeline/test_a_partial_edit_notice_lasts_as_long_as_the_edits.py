from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke.completion_quiesce import partial_child_edits, record_partial_child_edits
from ralph.git import proposal_seal
from ralph.git.commit_result import CommitCreationResult, CommitCreationStatus
from ralph.pipeline import commit_executor
from ralph.pipeline.commit_executor import execute_commit_effect
from ralph.pipeline.effects import CommitEffect
from ralph.pipeline.runner import execute_pending_rollback
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy

if TYPE_CHECKING:
    from pathlib import Path

_SHA = "a" * 40
_COMMIT = "---\ntype: commit\nsubject: feat: half\n---\n"
_SKIP = "---\ntype: skip\nreason: nothing to commit\n---\n"


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(commit_executor, "get_head_sha", lambda _root: _SHA)
    record_partial_child_edits(tmp_path, agent="opencode", children=("ses_child",))
    return tmp_path


def _commit(root: Path, document: str = _COMMIT, *, work: bool = True, rest: bool = False) -> None:
    message = root / "commit_message.md"
    message.write_text(document, encoding="utf-8")
    execute_commit_effect(
        CommitEffect(message_file=str(message)),
        root,
        create_commit_fn=lambda *_args, **_kwargs: CommitCreationResult(
            CommitCreationStatus.CREATED, sha=_SHA
        ),
        stage_all_fn=lambda *_args, **_kwargs: None,
        has_commit_work_fn=lambda _root: work,
        render_commit_message_fn=lambda *_args: None,
        has_residual_work_fn=lambda _root: rest,
    )


def test_the_commit_of_the_edits_removes_the_notice(root: Path) -> None:
    _commit(root)

    assert partial_child_edits(root) == ()


def test_edits_that_are_gone_need_no_notice(root: Path) -> None:
    _commit(root, work=False)

    assert partial_child_edits(root) == ()


def test_a_commit_that_leaves_edits_behind_keeps_the_notice(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = iter([["a.py"], ["b.py"]])
    monkeypatch.setattr(commit_executor, "list_changed_paths", lambda _root: next(changed))

    _commit(root, rest=True)

    assert partial_child_edits(root) == ("ses_child",)


def test_a_skipped_commit_keeps_the_notice(root: Path) -> None:
    _commit(root, _SKIP)

    assert partial_child_edits(root) == ("ses_child",)


@pytest.mark.parametrize(("kept", "notice"), [(False, ()), (True, ("ses_child",))])
def test_a_rollback_removes_the_notice_only_with_the_edits(
    root: Path, monkeypatch: pytest.MonkeyPatch, *, kept: bool, notice: tuple[str, ...]
) -> None:
    monkeypatch.setattr(proposal_seal, "rollback", lambda *_args, **_kwargs: None)

    execute_pending_rollback(
        PipelineState(
            phase="development",
            rollback_ref="refs/ralph/proposals/run/1",
            rollback_pending=True,
            rejected_work_kept=kept,
        ),
        root,
        load_policy(root / ".agent").pipeline,
        checkpoint_path=root / "rollback.json",
    )

    assert partial_child_edits(root) == notice
