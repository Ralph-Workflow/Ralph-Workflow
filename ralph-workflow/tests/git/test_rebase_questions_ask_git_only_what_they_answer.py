from __future__ import annotations

import os
import re
import shutil
import time
from typing import TYPE_CHECKING

import pytest
from git import Repo

from ralph.git import merge as merge_module
from ralph.git.git_run_result import GitRunResult, timed_out_result
from ralph.git.operation_snapshot import OperationState, observe_operation_snapshot
from ralph.git.rebase.rebase_continuation import (
    ConflictRemainingError,
    RebaseContinuationError,
    continue_rebase_at,
    has_index_conflicts,
    rebase_in_progress_at,
)
from tests._scenario_git import git
from tests._scenario_harness import paused_text_rebase

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e

_MARKED = "<<<<<<< HEAD\ntarget\n=======\nfeature\n>>>>>>> feature change\n"
_TRACED_COMMAND = re.compile(r"trace: built-in: git (\S+)")


@pytest.fixture(scope="module")
def paused_rebase_template(
    tmp_path_factory: pytest.TempPathFactory, _git_repo_template: Path
) -> Path:
    root = tmp_path_factory.mktemp("paused-rebase") / "repo"
    shutil.copytree(_git_repo_template, root)
    paused_text_rebase(root)
    return root


@pytest.fixture
def paused_rebase(tmp_path: Path, paused_rebase_template: Path) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(paused_rebase_template, root)
    return root


def _has_conflicts(root: Path) -> bool | None:
    repo = Repo(root)
    try:
        return has_index_conflicts(repo)
    except RebaseContinuationError:
        return None
    finally:
        repo.close()


def _stage(root: Path, content: str) -> None:
    (root / "shared.txt").write_text(content, encoding="utf-8")
    git(root, "add", "shared.txt")


def _untouched(_root: Path) -> None:
    pass


def _aborted(root: Path) -> None:
    git(root, "rebase", "--abort")


def _resolved_but_not_staged(root: Path) -> None:
    (root / "shared.txt").write_text("target feature\n", encoding="utf-8")


def _resolved_and_staged(root: Path) -> None:
    _stage(root, "target feature\n")


def _markers_staged(root: Path) -> None:
    _stage(root, _MARKED)


def _staged_file_missing_from_the_object_store(root: Path) -> None:
    _stage(root, "lost\n")
    blob = git(root, "rev-parse", ":shared.txt")
    (root / ".git" / "objects" / blob[:2] / blob[2:]).unlink()


def _staged_with_a_corrupt_index(root: Path) -> None:
    _stage(root, "target feature\n")
    (root / ".git" / "index").write_bytes(b"not an index")


def _staged_while_the_index_is_locked(root: Path) -> None:
    _stage(root, "target feature\n")
    (root / ".git" / "index.lock").touch()


def _only_the_head_and_a_conflict_left(root: Path) -> None:
    shutil.rmtree(root / ".git" / "rebase-merge")
    (root / ".git" / "rebase-merge").mkdir()
    git(root, "symbolic-ref", "HEAD", "refs/heads/feature")


def _only_the_head_left(root: Path) -> None:
    _only_the_head_and_a_conflict_left(root)
    _stage(root, "target feature\n")


def _merge_instead(root: Path) -> None:
    git(root, "rebase", "--abort")
    git(root, "merge", "main", check=False)


@pytest.mark.parametrize(
    ("change", "in_progress", "conflicts"),
    [
        (_aborted, False, False),
        (_untouched, True, True),
        (_resolved_but_not_staged, True, True),
        (_resolved_and_staged, True, False),
        (_markers_staged, True, False),
        (_staged_file_missing_from_the_object_store, True, False),
        (_staged_with_a_corrupt_index, True, None),
        (_staged_while_the_index_is_locked, True, False),
        (_only_the_head_and_a_conflict_left, True, True),
        (_only_the_head_left, False, False),
        (_merge_instead, False, True),
    ],
)
def test_the_answer_matches_the_full_snapshot_in_every_state(
    paused_rebase: Path,
    change: Callable[[Path], None],
    in_progress: bool,
    conflicts: bool | None,
) -> None:
    change(paused_rebase)

    snapshot = observe_operation_snapshot(paused_rebase)

    assert rebase_in_progress_at(paused_rebase) is in_progress
    assert (snapshot.operation_state is OperationState.REBASE_PAUSED) is in_progress
    assert _has_conflicts(paused_rebase) is conflicts
    assert (bool(snapshot.unmerged_paths) if snapshot.unmerged_query_ok else None) is conflicts


def _failing(args: Sequence[str], **_kwargs: object) -> GitRunResult:
    return GitRunResult(args=("git", *args), returncode=128, stdout="", stderr="fatal: broken")


def _timing_out(args: Sequence[str], **_kwargs: object) -> GitRunResult:
    return timed_out_result(("git", *args), 1.0)


def _not_starting(_args: Sequence[str], **_kwargs: object) -> GitRunResult:
    raise OSError("cannot start git")


@pytest.mark.parametrize("broken_git", [_failing, _timing_out, _not_starting])
def test_a_failed_index_query_is_never_read_as_no_conflicts(
    monkeypatch: pytest.MonkeyPatch,
    paused_rebase: Path,
    broken_git: Callable[..., GitRunResult],
) -> None:
    monkeypatch.setattr(merge_module, "run_git", broken_git)

    assert rebase_in_progress_at(paused_rebase)
    assert _has_conflicts(paused_rebase) is None
    with pytest.raises(RebaseContinuationError, match="Unable to inspect git index"):
        continue_rebase_at(paused_rebase)


def test_a_stale_index_lock_is_still_cleared_by_the_question(paused_rebase: Path) -> None:
    _staged_while_the_index_is_locked(paused_rebase)
    lock = paused_rebase / ".git" / "index.lock"
    long_ago = time.time() - 86400
    os.utime(lock, (long_ago, long_ago))

    assert rebase_in_progress_at(paused_rebase)
    assert not lock.exists()


def _commands_started_by(
    question: Callable[[], object], monkeypatch: pytest.MonkeyPatch, trace: Path
) -> list[str]:
    monkeypatch.setenv("GIT_TRACE", str(trace))
    question()
    monkeypatch.delenv("GIT_TRACE")
    return _TRACED_COMMAND.findall(trace.read_text(encoding="utf-8"))


@pytest.mark.parametrize("change", [_untouched, _resolved_and_staged])
@pytest.mark.parametrize("question", [rebase_in_progress_at, _has_conflicts])
def test_a_yes_or_no_question_asks_git_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    paused_rebase: Path,
    question: Callable[[Path], object],
    change: Callable[[Path], None],
) -> None:
    change(paused_rebase)

    commands = _commands_started_by(
        lambda: question(paused_rebase), monkeypatch, tmp_path / "trace"
    )

    assert commands == ["ls-files"]


def test_continuing_a_rebase_does_not_ask_for_facts_it_ignores(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paused_rebase: Path
) -> None:
    _resolved_and_staged(paused_rebase)

    commands = _commands_started_by(
        lambda: continue_rebase_at(paused_rebase), monkeypatch, tmp_path / "trace"
    )

    assert "rebase" in commands
    assert {"diff", "write-tree"}.isdisjoint(commands[: commands.index("rebase")])
    assert not rebase_in_progress_at(paused_rebase)


def test_a_conflict_still_stops_the_continuation(paused_rebase: Path) -> None:
    with pytest.raises(ConflictRemainingError):
        continue_rebase_at(paused_rebase)
    assert rebase_in_progress_at(paused_rebase)
