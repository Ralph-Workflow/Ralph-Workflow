from __future__ import annotations

import itertools
import subprocess
import tarfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from loguru import logger

from ralph.git import merge, merge_obstructions, subprocess_runner
from ralph.git.git_run_result import GitRunResult
from ralph.pipeline import auto_integrate_backup_refs, integration_ladder, run_loop
from ralph.pipeline.auto_integrate_record import IntegrationRecord
from ralph.pipeline.integration_attempt_ledger import AttemptLedger
from ralph.pipeline.integration_decision import CleanupLadderRung
from ralph.pipeline.integration_diagnostic import escalate_record_fact_outcome
from ralph.pipeline.integration_ladder import (
    LadderStepResult,
    default_git_plumbing,
    run_ladder_rung,
)
from ralph.pipeline.integration_owner import RecordFactOutcome
from ralph.pipeline.state import PipelineState
from tests._fake_git_clock import FakeClock
from tests._integration_ladder_fakes import _FakeEnvProbe
from tests._planning_start import planning_context

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.git.git_call_policy import GitCallClass

pytestmark = pytest.mark.subprocess_e2e

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_folder_is_not_deleted_to_create_it_again": (
        "recreate_worktree is gone: it has changed nothing since a worktree is no longer deleted "
        "to create it again, and the last resort could not reach it without a .git link"
    ),
}

_OLD_COPY = "refs/ralph-backup/from-weeks-ago"
_RUN_GIT = subprocess_runner.run_git


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _commit(root: Path, name: str, content: str) -> None:
    (root / name).write_text(content, encoding="utf-8")
    _git(root, "add", "--", name)
    _git(root, "commit", "--quiet", "-m", name)


@pytest.fixture
def folder(tmp_git_repo: Path) -> Path:
    _git(tmp_git_repo, "branch", "-M", "main")
    (tmp_git_repo / ".gitignore").write_text(".worktrees/\n.agent/\n", encoding="utf-8")
    (tmp_git_repo / "app.txt").write_text("base\n", encoding="utf-8")
    _commit(tmp_git_repo, "other.txt", "base\n")
    _git(tmp_git_repo, "add", "--all")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "base")
    run = tmp_git_repo / ".worktrees" / "run"
    _git(tmp_git_repo, "worktree", "add", "--quiet", "-b", "feature", str(run))
    _commit(tmp_git_repo, "landed.txt", "from someone else\n")
    return run


class _OneFailure:
    def __init__(self, number: int) -> None:
        self.left = number

    def __call__(
        self,
        args: tuple[str, ...],
        *,
        cwd: Path,
        label: str,
        options: subprocess_runner.GitRunOptions | None = None,
        call_class: GitCallClass | None = None,
    ) -> GitRunResult:
        self.left -= 1
        if self.left == 0:
            return GitRunResult(args=("git", *args), returncode=128, stdout="", stderr="no answer")
        return _RUN_GIT(args, cwd=cwd, label=label, options=options, call_class=call_class)


def _own_commits(run: Path) -> None:
    _commit(run, "first.txt", "first\n")
    _commit(run, "second.txt", "second\n")
    _commit(run, "third.txt", "third\n")


def _uncommitted(run: Path) -> None:
    (run / "app.txt").write_text("edited\n", encoding="utf-8")
    (run / "staged.txt").write_text("staged\n", encoding="utf-8")
    _git(run, "add", "staged.txt")
    (run / "untracked.txt").write_text("untracked\n", encoding="utf-8")


def _open_merge(run: Path) -> None:
    git_dir = _git(run, "rev-parse", "--absolute-git-dir").strip()
    (run / git_dir / "MERGE_HEAD").write_text(_git(run, "rev-parse", "main"), encoding="utf-8")


def _state(run: Path) -> tuple[str, str, dict[str, str]]:
    files = {
        path.name: path.read_text(encoding="utf-8") for path in run.glob("*.txt") if path.is_file()
    }
    return _git(run, "for-each-ref", "refs/heads/"), _git(run, "status", "--porcelain=v2"), files


def _planning(run: Path) -> None:
    verdict = MagicMock(ladder_rung=CleanupLadderRung.FRESH_WORKTREE)
    run_loop.execute_owner_ladder_rung(planning_context(run), run, verdict, "main")


def _diagnostic(run: Path) -> None:
    tip = _git(run, "rev-parse", "HEAD").strip()
    record = IntegrationRecord.model_validate(
        {"phase": "integrating", "target": "main", "pre_feature_sha": tip, "pre_target_sha": tip}
    )
    escalate_record_fact_outcome(run, record, RecordFactOutcome.STALE_INTENT, reason="test")


def _remember(run: Path, **evidence: str) -> AttemptLedger:
    ledger = AttemptLedger(run)
    ledger.persist(replace(ledger.read(), ladder_evidence=evidence))
    return ledger


@pytest.mark.parametrize("caller", [_planning, _diagnostic])
@pytest.mark.parametrize(
    ("prepare", "reason"),
    [
        ((_own_commits, _uncommitted), "own-commits-not-in-the-target"),
        ((_own_commits,), "own-commits-not-in-the-target"),
        ((_uncommitted,), "uncommitted-changes"),
    ],
)
def test_a_folder_with_work_of_its_own_is_never_moved_to_the_target(
    folder: Path,
    caller: Callable[[Path], None],
    prepare: tuple[Callable[[Path], None], ...],
    reason: str,
) -> None:
    for step in prepare:
        step(folder)
    _git(folder, "update-ref", _OLD_COPY, "main")
    ledger = _remember(
        folder,
        **{
            "rung:save_and_restore": "failed:earlier",
            "rung:preserve_via_temp_index": "succeeded:earlier",
            "rung:quarantine_and_restore": "failed:earlier",
            "preserved:alternate_preservation": _OLD_COPY,
        },
    )
    before = _state(folder)
    worktrees = _git(folder, "worktree", "list")

    caller(folder)

    assert _state(folder) == before
    assert _git(folder, "worktree", "list") == worktrees
    evidence = ledger.read().ladder_evidence
    assert evidence["rung:rebuild_in_fresh_worktree"] == f"failed:not-moved:{reason}"
    if _uncommitted in prepare:
        copy = evidence["preserved:alternate_preservation"]
        assert copy != _OLD_COPY
        assert _git(folder, "show", f"{copy}:app.txt") == "base\n"
        assert _git(folder, "show", f"{copy}:staged.txt") == "staged\n"
        assert _git(folder, "show", f"{copy}^2:app.txt") == "edited\n"
        assert _git(folder, "show", f"{copy}^2:untracked.txt") == "untracked\n"


def test_a_clean_folder_without_commits_of_its_own_follows_the_target(folder: Path) -> None:
    _planning(folder)

    assert _git(folder, "rev-parse", "HEAD") == _git(folder, "rev-parse", "main")
    assert (folder / "landed.txt").read_text(encoding="utf-8") == "from someone else\n"
    evidence = AttemptLedger(folder).read().ladder_evidence
    assert evidence["rung:rebuild_in_fresh_worktree"] == "succeeded:moved-to=main"


def test_no_single_failed_git_call_moves_or_changes_the_folder(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _state(folder)
    refused = 0
    for number in itertools.count(1):
        failure = _OneFailure(number)
        for module in (subprocess_runner, merge, merge_obstructions):
            monkeypatch.setattr(module, "run_git", failure)
        result = default_git_plumbing().follow_target(folder, "main")
        monkeypatch.undo()
        if failure.left > 0:
            break
        assert result != "moved"
        assert _state(folder) == before
        refused += 1
    assert result == "moved"
    assert refused == 4


@pytest.mark.parametrize("missing", ["target", "operation"])
def test_a_missing_answer_of_git_never_moves_the_folder(folder: Path, missing: str) -> None:
    before = _state(folder)
    if missing == "operation":
        git_dir = folder / _git(folder, "rev-parse", "--absolute-git-dir").strip()
        (git_dir / "REVERT_HEAD").symlink_to("REVERT_HEAD")
    target = "main" if missing == "operation" else "no-such-branch"

    assert default_git_plumbing().follow_target(folder, target) == "git-gave-no-answer"
    assert _state(folder) == before


def test_a_folder_in_the_middle_of_a_merge_is_not_moved(folder: Path) -> None:
    _open_merge(folder)

    assert default_git_plumbing().follow_target(folder, "main") == "operation-in-progress"


def test_commits_that_the_target_does_not_have_are_not_recorded_as_landed(folder: Path) -> None:
    _own_commits(folder)
    tip = _git(folder, "rev-parse", "HEAD").strip()
    _git(folder, "reset", "--quiet", "--hard", "main")
    record = IntegrationRecord.model_validate(
        {"phase": "integrating", "target": "main", "pre_feature_sha": tip, "pre_target_sha": tip}
    )
    rungs = ("save_and_restore", "preserve_via_temp_index", "quarantine_and_restore")
    later = ("rebuild_in_fresh_worktree", "adapt_environment_and_retry")
    ledger = _remember(folder, **{f"rung:{name}": "failed:earlier" for name in (*rungs, *later)})

    escalate_record_fact_outcome(
        folder,
        record,
        RecordFactOutcome.DIAGNOSTIC_BUDGET_SPENT,
        reason="test",
        ledger=ledger,
        feature_tip=tip,
    )

    assert "landing:completion_in_place" not in ledger.read().ladder_evidence


@pytest.mark.parametrize("step", ["quarantine", "last resort"])
def test_a_file_that_git_no_longer_tracks_is_saved_before_it_is_replaced(
    folder: Path, step: str
) -> None:
    _git(folder, "rm", "--quiet", "--cached", "app.txt")
    (folder / "app.txt").write_text("mine\n", encoding="utf-8")
    git = default_git_plumbing()
    shown: list[str] = []
    sink = logger.add(lambda message: shown.append(str(message)), level="WARNING")
    try:
        done = (
            git.restore_tree_to_head(folder)
            if step == "quarantine"
            else git.reset_hard(folder, "HEAD")
        )
    finally:
        logger.remove(sink)

    assert done
    assert (folder / "app.txt").read_text(encoding="utf-8") == "base\n"
    (copy,) = folder.parents[1].glob(".git/ralph-saved-files/*/app.txt")
    assert copy.read_text(encoding="utf-8") == "mine\n"
    assert str(copy) in "".join(shown)


def _quarantine(folder: Path, *paths: str) -> LadderStepResult:
    return run_ladder_rung(
        CleanupLadderRung.QUARANTINE,
        root=folder,
        ledger=AttemptLedger(folder),
        target="main",
        paths=paths,
    )


def test_the_quarantine_step_does_nothing_without_a_file_to_quarantine(folder: Path) -> None:
    _commit(folder, "landed.txt", "mine\n")
    with pytest.raises(subprocess.CalledProcessError):
        _git(folder, "merge", "--quiet", "main")
    (folder / "landed.txt").write_text("half resolved\n", encoding="utf-8")
    before = _state(folder)

    assert _quarantine(folder).reason == "failed:nothing-to-quarantine"
    assert _state(folder) == before


@pytest.mark.parametrize("mark", ["--assume-unchanged", "--skip-worktree"])
def test_the_quarantine_step_never_resets_edits_that_git_does_not_show(
    folder: Path, mark: str
) -> None:
    _uncommitted(folder)
    _git(folder, "update-index", mark, "other.txt")
    (folder / "other.txt").write_text("hidden\n", encoding="utf-8")

    assert _quarantine(folder, "untracked.txt").reason == "failed:restore-tree-to-head"
    assert (folder / "other.txt").read_text(encoding="utf-8") == "hidden\n"
    assert (folder / "app.txt").read_text(encoding="utf-8") == "edited\n"


def test_the_quarantine_step_resets_nothing_when_hidden_files_cannot_be_read(folder: Path) -> None:
    _uncommitted(folder)
    _git(folder, "update-index", "--skip-worktree", "other.txt")
    (folder / "other.txt").unlink()

    assert _quarantine(folder, "untracked.txt").reason == "failed:restore-tree-to-head"
    assert not (folder / "other.txt").exists()
    assert (folder / "app.txt").read_text(encoding="utf-8") == "edited\n"


def test_a_step_counts_as_verified_only_after_a_check(folder: Path) -> None:
    unchecked = run_ladder_rung(
        CleanupLadderRung.ALTERNATE_PRESERVATION,
        root=folder,
        ledger=AttemptLedger(folder),
        target="main",
    )

    assert unchecked.outcome == "succeeded"
    assert not unchecked.post_condition_verified


def test_planning_checks_whether_a_cleanup_step_changed_anything(folder: Path) -> None:
    _uncommitted(folder)
    verdict = MagicMock(ladder_rung=CleanupLadderRung.ALTERNATE_PRESERVATION)

    run_loop.execute_owner_ladder_rung(planning_context(folder), folder, verdict, "main")

    evidence = AttemptLedger(folder).read().ladder_evidence
    assert evidence["rung:preserve_via_temp_index"].startswith("failed:post-condition:")


@pytest.mark.parametrize("failure", ["no ref", "disk full"])
def test_a_cleanup_step_leaves_the_temporary_files_of_agents(
    folder: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    _uncommitted(folder)
    kept = [
        folder / ".agent" / name
        for name in ("tmp/plan.md", "tmp/partial_development_result.json", "integration.staging")
    ]
    for path in kept:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("still needed\n", encoding="utf-8")
    reminders: list[str] = []
    git = default_git_plumbing()
    monkeypatch.setattr(type(git), "commit_dirt", lambda *_: None)

    step = run_ladder_rung(
        CleanupLadderRung.ALTERNATE_PRESERVATION
        if failure == "no ref"
        else CleanupLadderRung.ENVIRONMENT_DEGRADE,
        root=folder,
        ledger=AttemptLedger(folder),
        git=git,
        env=_FakeEnvProbe("disk_full"),
        clock=FakeClock(),
        remind=reminders.append,
    )

    assert step.preserved_sidecar if failure == "no ref" else step.outcome == "waiting"
    assert [path.read_text(encoding="utf-8") for path in kept] == ["still needed\n"] * 3
    assert (str(folder / ".agent" / "tmp") in "".join(reminders)) is (failure == "disk full")


@pytest.fixture
def _only_kept_work_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_loop, "run_startup_integration", lambda *_: None)
    monkeypatch.setattr(run_loop, "dispatch_owner_ladder_rung", lambda *_: (None, None, "break"))


def _unmerged(run: Path) -> None:
    _commit(run, "landed.txt", "mine\n")
    with pytest.raises(subprocess.CalledProcessError):
        _git(run, "merge", "--quiet", "main")
    git_dir = run / _git(run, "rev-parse", "--absolute-git-dir").strip()
    (git_dir / "MERGE_HEAD").unlink()


def _without_a_target(run: Path) -> None:
    _uncommitted(run)
    _git(run, "update-ref", "-d", "refs/heads/main")


@pytest.mark.usefixtures("_only_kept_work_decides")
@pytest.mark.parametrize("prepare", [_own_commits, _without_a_target, _unmerged])
def test_planning_stays_blocked_when_kept_work_is_not_the_reason(
    folder: Path, prepare: Callable[[Path], None]
) -> None:
    prepare(folder)
    state = PipelineState(phase="planning", uncommitted_work_kept=True)

    _, blocked = run_loop.ensure_planning_in_sync(state, planning_context(folder), "planning")

    assert blocked is not None


@pytest.mark.usefixtures("_only_kept_work_decides")
@pytest.mark.parametrize("flag", ["rejected_work_kept", "uncommitted_work_kept"])
@pytest.mark.parametrize("merging", [False, True])
def test_planning_goes_on_while_kept_work_blocks_the_integration(
    folder: Path, flag: str, *, merging: bool
) -> None:
    _own_commits(folder)
    _uncommitted(folder)
    if merging:
        _open_merge(folder)
    before = _state(folder)
    state = PipelineState(phase="planning").copy_with(**{flag: True})

    planned, blocked = run_loop.ensure_planning_in_sync(state, planning_context(folder), "planning")

    assert (blocked is not None) is merging
    assert planned.phase == "planning"
    assert _state(folder) == before


def test_the_quarantine_step_fails_when_changes_are_not_put_back(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _uncommitted(folder)
    monkeypatch.setattr(integration_ladder, "reapply_preserved_progress", lambda *_: False)
    ledger = AttemptLedger(folder)

    step = _quarantine(folder, "untracked.txt")

    assert step.reason == "failed:put-changes-back"
    assert "not-put-back:uncommitted-changes" in ledger.read().ladder_evidence


def _last_fallback(project: Path, monkeypatch: pytest.MonkeyPatch) -> LadderStepResult:
    monkeypatch.setattr(auto_integrate_backup_refs, "preserve_dirt_commit", lambda *_: None)
    return run_ladder_rung(
        CleanupLadderRung.ALTERNATE_PRESERVATION,
        root=project,
        ledger=AttemptLedger(project),
        clock=FakeClock(),
    )


def _take_back(top: Path, step: LadderStepResult) -> None:
    assert step.preserved_sidecar is not None
    patch = Path(step.preserved_sidecar)
    with tarfile.open(patch.with_suffix(".tar")) as saved:
        new = [member for member in saved.getmembers() if not (top / member.name).exists()]
        _git(top, "apply", str(patch))
        new = [member for member in new if not (top / member.name).exists()]
        saved.extractall(top, members=new, filter="data")


@pytest.mark.parametrize("below", [".", "project"])
def test_the_last_fallback_saves_everything_although_a_file_was_deleted(
    folder: Path, monkeypatch: pytest.MonkeyPatch, below: str
) -> None:
    project = folder / below
    project.mkdir(exist_ok=True)
    _commit(folder, "project.txt", "base\n")
    _uncommitted(folder)
    (project / "here.txt").write_text("here\n", encoding="utf-8")
    (folder / "other.txt").unlink()

    step = _last_fallback(project, monkeypatch)

    assert step.outcome == "succeeded"
    _git(folder, "reset", "--quiet", "--hard")
    (folder / "untracked.txt").unlink()
    (project / "here.txt").unlink()
    _take_back(folder, step)
    assert (folder / "app.txt").read_text(encoding="utf-8") == "edited\n"
    assert (folder / "staged.txt").read_text(encoding="utf-8") == "staged\n"
    assert (folder / "untracked.txt").read_text(encoding="utf-8") == "untracked\n"
    assert (project / "here.txt").read_text(encoding="utf-8") == "here\n"
    assert not (folder / "other.txt").exists()


@pytest.mark.parametrize("afterwards", ["edited again", "set back", "deleted"])
def test_the_last_fallback_also_saves_what_was_staged(
    folder: Path, monkeypatch: pytest.MonkeyPatch, afterwards: str
) -> None:
    app = folder / "app.txt"
    app.write_text("staged\n", encoding="utf-8")
    (folder / "new.txt").write_text("staged\n", encoding="utf-8")
    _git(folder, "add", "app.txt", "new.txt")
    later = {"edited again": "edited\n", "set back": "base\n"}
    if afterwards in later:
        app.write_text(later[afterwards], encoding="utf-8")
        (folder / "new.txt").write_text(later[afterwards], encoding="utf-8")
    else:
        app.unlink()
        (folder / "new.txt").unlink()

    step = _last_fallback(folder, monkeypatch)

    assert step.outcome == "succeeded"
    assert step.preserved_sidecar is not None
    _git(folder, "reset", "--quiet", "--hard")
    _git(folder, "apply", str(Path(step.preserved_sidecar).with_suffix(".staged.patch")))
    assert app.read_text(encoding="utf-8") == "staged\n"
    assert (folder / "new.txt").read_text(encoding="utf-8") == "staged\n"


@pytest.mark.parametrize("failing", ["write-patch", "read-patch"])
@pytest.mark.parametrize("call", [1, 2])
def test_the_last_fallback_claims_no_copy_when_a_patch_fails(
    folder: Path, monkeypatch: pytest.MonkeyPatch, failing: str, call: int
) -> None:
    _uncommitted(folder)
    asked: list[str] = []

    def _route(args: tuple[str, ...], **kwargs: object) -> GitRunResult:
        asked.append(str(kwargs["label"]))
        label = f"integration-ladder:{failing}"
        if asked[-1] == label and asked.count(label) == call:
            return GitRunResult(args=args, returncode=128, stdout="", stderr="no answer")
        return _RUN_GIT(args, **kwargs)

    monkeypatch.setattr(subprocess_runner, "run_git", _route)

    step = _last_fallback(folder, monkeypatch)

    assert step.outcome == "failed"
    assert step.preserved_sidecar is None


def _copies(step: LadderStepResult) -> list[Path]:
    assert step.preserved_sidecar is not None
    return sorted(Path(step.preserved_sidecar).parent.iterdir())


def _without_changes(folder: Path) -> None:
    _git(folder, "reset", "--quiet", "--hard")
    _git(folder, "clean", "--quiet", "-fd", "--exclude=.agent")


def _write_work(folder: Path, text: str) -> None:
    (folder / "app.txt").write_text(f"staged {text}", encoding="utf-8")
    _git(folder, "add", "app.txt")
    (folder / "app.txt").write_text(text, encoding="utf-8")
    (folder / "untracked.txt").write_text(text, encoding="utf-8")


def test_a_second_rescue_keeps_the_copy_of_the_first(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: dict[str, LadderStepResult] = {}
    for text in ("first\n", "second\n"):
        _write_work(folder, text)
        steps[text] = _last_fallback(folder, monkeypatch)
        _without_changes(folder)

    for text, step in steps.items():
        _take_back(folder, step)
        assert (folder / "app.txt").read_text(encoding="utf-8") == text
        assert (folder / "untracked.txt").read_text(encoding="utf-8") == text
        _without_changes(folder)
        staged = Path(str(step.preserved_sidecar)).with_suffix(".staged.patch")
        _git(folder, "apply", str(staged))
        assert (folder / "app.txt").read_text(encoding="utf-8") == f"staged {text}"
        _without_changes(folder)


def test_a_repeated_rescue_of_the_same_work_keeps_one_copy(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_work(folder, "mine\n")

    first = _last_fallback(folder, monkeypatch)
    files = _copies(first)
    second = _last_fallback(folder, monkeypatch)

    assert second.preserved_sidecar == first.preserved_sidecar
    assert _copies(second) == files


def test_a_failed_rescue_leaves_the_earlier_copy_as_it_is(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_work(folder, "first\n")
    first = _last_fallback(folder, monkeypatch)
    before = {file: file.read_bytes() for file in _copies(first)}
    _write_work(folder, "second\n")
    git = default_git_plumbing()
    write_patch = type(git).write_patch
    monkeypatch.setattr(type(git), "write_patch", lambda *args: write_patch(*args) and False)

    second = _last_fallback(folder, monkeypatch)

    assert second.outcome == "failed"
    assert {file: file.read_bytes() for file in _copies(first)} == before


def test_two_quarantines_in_the_same_second_keep_both_files(folder: Path) -> None:
    for text in ("first\n", "second\n"):
        (folder / "stray.txt").write_text(text, encoding="utf-8")
        step = run_ladder_rung(
            CleanupLadderRung.QUARANTINE,
            root=folder,
            ledger=AttemptLedger(folder),
            clock=FakeClock(),
            target="main",
            paths=("stray.txt",),
        )
        assert len(step.quarantined_paths) == 1

    kept = (folder / ".agent" / "quarantine").glob("*/stray.txt")

    assert sorted(file.read_text(encoding="utf-8") for file in kept) == ["first\n", "second\n"]
