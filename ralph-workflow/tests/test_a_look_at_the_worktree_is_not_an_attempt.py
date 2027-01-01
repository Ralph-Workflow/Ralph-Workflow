from __future__ import annotations

import subprocess
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from git.exc import InvalidGitRepositoryError

from ralph.pipeline import run_loop
from ralph.pipeline.auto_integrate_catchup import (
    CATCHUP_DEFERRED_LOCAL_EDITS,
    CATCHUP_FAST_FORWARDED,
    CATCHUP_REFUSED,
    attempt_catchup_fast_forward,
)
from ralph.pipeline.auto_integrate_record import IntegrationRecord, write_record
from ralph.pipeline.integration_attempt_ledger import AttemptLedger, attempt_ledger_path
from ralph.pipeline.integration_decision import CleanupLadderRung
from ralph.pipeline.integration_observation import DirtShape
from ralph.pipeline.integration_owner import decide_integration_verdict
from ralph.pipeline.state import PipelineState
from tests._planning_start import SYNCED_WITH_MAIN, planning_context

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.pipeline import PlanningSyncVerdict

pytestmark = pytest.mark.subprocess_e2e


def _git(root: Path, *args: str) -> None:
    subprocess.run(("git", *args), cwd=root, check=True, capture_output=True)


def _commit(root: Path, content: str) -> None:
    (root / "app.txt").write_text(content, encoding="utf-8")
    _git(root, "add", "app.txt")
    _git(root, "commit", "--quiet", "-m", content.strip())


@pytest.fixture
def folder(tmp_git_repo: Path) -> Path:
    _git(tmp_git_repo, "branch", "-M", "main")
    (tmp_git_repo / ".git" / "info" / "exclude").write_text(".agent/\nrun/\n", encoding="utf-8")
    _commit(tmp_git_repo, "base\n")
    run = tmp_git_repo / "run"
    _git(tmp_git_repo, "worktree", "add", "--quiet", "-b", "feature", str(run))
    _commit(tmp_git_repo, "landed\n")
    return run


def _saturated(folder: Path) -> AttemptLedger:
    ledger = AttemptLedger(folder)
    for _ in range(8):
        ledger.charge(
            "ahead|tracked_changes|none|none|attached", "save_and_restore", is_unknown=False
        )
    return ledger


def _start_planning(folder: Path) -> None:
    run_loop.ensure_planning_in_sync(
        PipelineState(phase="planning"), planning_context(folder), "planning"
    )


def test_the_background_check_counts_nothing_and_the_cleanup_starts_at_its_first_step(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rungs: list[CleanupLadderRung | None] = []

    def _note(
        _ctx: object, _root: Path, _target: str, verdict: PlanningSyncVerdict, *_: object
    ) -> tuple[None, None, str]:
        rungs.append(verdict.ladder_rung)
        return None, None, "break"

    monkeypatch.setattr(run_loop, "run_startup_integration", lambda *_: None)
    monkeypatch.setattr(run_loop, "dispatch_owner_ladder_rung", _note)
    (folder / "app.txt").write_text("still being edited\n", encoding="utf-8")
    ledger = AttemptLedger(folder)

    for _ in range(5):
        assert (
            attempt_catchup_fast_forward(SYNCED_WITH_MAIN, folder) == CATCHUP_DEFERRED_LOCAL_EDITS
        )

    assert ledger.read().repeat_counts == {}
    _start_planning(folder)
    assert rungs == [CleanupLadderRung.NORMAL_CLEANUP]
    assert ledger.read().repeat_counts


def test_the_background_check_still_counts_a_stale_record_until_it_lets_the_update_through(
    folder: Path,
) -> None:
    (folder / "own.txt").write_text("not in the way\n", encoding="utf-8")
    tip = "0" * 40
    write_record(
        folder,
        IntegrationRecord.model_validate(
            {
                "phase": "integrating",
                "target": "main",
                "pre_feature_sha": tip,
                "pre_target_sha": tip,
            }
        ),
    )

    outcomes = [attempt_catchup_fast_forward(SYNCED_WITH_MAIN, folder) for _ in range(8)]

    assert outcomes[0].startswith(CATCHUP_REFUSED)
    assert CATCHUP_FAST_FORWARDED in outcomes


def test_counts_are_cleared_once_the_worktree_is_clean_and_in_sync(folder: Path) -> None:
    ledger = _saturated(folder)
    ledger.publish_rung_result("key", "kept")
    _git(folder, "merge", "--quiet", "--ff-only", "main")

    _start_planning(folder)

    state = ledger.read()
    assert state.repeat_counts == {}
    assert state.rung.value == "repair"
    assert state.shared_rung_results == {"key": "kept"}


def test_used_up_unclear_answers_are_cleared_too(folder: Path) -> None:
    ledger = AttemptLedger(folder)
    ledger.persist(replace(ledger.read(), unknown_attempts=3))
    _git(folder, "merge", "--quiet", "--ff-only", "main")

    _start_planning(folder)

    assert ledger.read().unknown_attempts == 0


def test_counts_stay_while_there_are_uncommitted_changes(folder: Path) -> None:
    ledger = _saturated(folder)
    before = ledger.read()
    _git(folder, "merge", "--quiet", "--ff-only", "main")
    (folder / "app.txt").write_text("still being edited\n", encoding="utf-8")

    _start_planning(folder)

    assert ledger.read() == before


def test_planning_starts_and_keeps_the_counts_when_git_gives_no_answer(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _saturated(folder)
    before = ledger.read()
    _git(folder, "merge", "--quiet", "--ff-only", "main")

    def no_answer(root: object) -> bool:
        raise InvalidGitRepositoryError(root)

    monkeypatch.setattr("ralph.git.operations.has_uncommitted_changes", no_answer)

    _start_planning(folder)

    assert ledger.read() == before


@pytest.mark.parametrize(
    ("shape", "earlier"), [(DirtShape.NONE, 0), (DirtShape.UNSTAGED_MODIFICATION, 4)]
)
def test_a_look_counts_nothing_whatever_the_answer_to_the_changes_is(
    folder: Path, shape: DirtShape, earlier: int
) -> None:
    (folder / "app.txt").write_text("still being edited\n", encoding="utf-8")
    for _ in range(earlier):
        decide_integration_verdict(folder, target="main", dirt_shape=shape)
    ledger = AttemptLedger(folder)
    before = ledger.read()

    look = decide_integration_verdict(
        folder, target="main", dirt_shape=shape, count_uncommitted_changes=False
    )

    assert ledger.read() == before
    assert not look.escalation_charged


def test_an_unreadable_ledger_is_not_replaced_by_an_empty_one(folder: Path) -> None:
    path = attempt_ledger_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("half written {", encoding="utf-8")

    AttemptLedger(folder).forget_repeats()

    assert path.read_text(encoding="utf-8") == "half written {"


def test_counts_stay_while_the_ledger_cannot_be_locked(folder: Path) -> None:
    ledger = _saturated(folder)
    before = ledger.read()
    path = attempt_ledger_path(folder)
    lock = path.with_name(f"{path.name}.lock")
    lock.unlink()
    lock.mkdir()

    ledger.forget_repeats()

    assert ledger.read() == before


def test_counts_are_cleared_when_planning_itself_brings_the_worktree_in_sync(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = _saturated(folder)

    def _integrate(*_: object) -> None:
        _git(folder, "merge", "--quiet", "--ff-only", "main")

    monkeypatch.setattr(run_loop, "run_startup_integration", _integrate)

    _start_planning(folder)

    assert ledger.read().repeat_counts == {}
