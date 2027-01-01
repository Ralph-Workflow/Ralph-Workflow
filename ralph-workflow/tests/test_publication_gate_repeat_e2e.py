from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import pytest
from git import Repo

from ralph.pipeline.gate_repeat import repeat_the_gate_development_was_told_about
from ralph.pipeline.publication_gate import (
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
    publication_gate_feedback,
)
from ralph.policy.loader import cached_default_policy_bundle
from tests._gate_passed_before import gate_passed_before

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_POLICY = "docs/ralph-workflow-policy/verification-policy.md"


def _commit(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    with Repo(root) as repo:
        repo.index.add([relative])
        repo.index.commit(f"change {relative}")


def _told_of_an_unproven_result(root: Path, runs: Path) -> None:
    _commit(root, _POLICY, f"RALPH-FACT: authoritative_verify_command: `echo run >> {runs}`\n")
    gate_passed_before(root)
    check_publication_gate(
        root, "HEAD", runner=lambda *_: PublicationGateRun(3, "test budget exhausted\n")
    )
    policy = cached_default_policy_bundle().pipeline
    assert publication_gate_feedback(root, policy, "development_commit") is not None


def test_an_unchanged_clean_checkout_repeats_the_gate_once(
    tmp_git_repo: Path, tmp_path: Path
) -> None:
    runs = tmp_path / "gate-runs.log"
    _told_of_an_unproven_result(tmp_git_repo, runs)

    assert repeat_the_gate_development_was_told_about(tmp_git_repo)
    assert not repeat_the_gate_development_was_told_about(tmp_git_repo)

    assert runs.read_text(encoding="utf-8").splitlines() == ["run"]
    record = last_publication_gate_result(tmp_git_repo)
    assert record is not None
    assert record.passed


def _add_a_new_file(root: Path) -> None:
    (root / "new.txt").write_text("not committed\n", encoding="utf-8")


def _change_a_tracked_file(root: Path) -> None:
    path = root / _POLICY
    path.write_text(f"{path.read_text(encoding='utf-8')}\nedited\n", encoding="utf-8")


def _break_the_index(root: Path) -> None:
    (root / ".git" / "index").write_bytes(b"not an index")


def _commit_another_tree(root: Path) -> None:
    _commit(root, "other.txt", "another tree\n")


@pytest.mark.parametrize(
    "change", [_add_a_new_file, _change_a_tracked_file, _break_the_index, _commit_another_tree]
)
def test_the_gate_is_not_repeated_unless_the_checkout_is_known_to_be_the_same(
    tmp_git_repo: Path, tmp_path: Path, change: Callable[[Path], None]
) -> None:
    runs = tmp_path / "gate-runs.log"
    _told_of_an_unproven_result(tmp_git_repo, runs)
    change(tmp_git_repo)

    assert not repeat_the_gate_development_was_told_about(tmp_git_repo)

    assert not runs.exists()
    record = last_publication_gate_result(tmp_git_repo)
    assert record is not None
    assert not record.passed
    assert record.awaits_repeat


def _no_slot(*_: object) -> None:
    return None


def _breaks(*_: object) -> NoReturn:
    raise OSError("no temporary folder")


@pytest.mark.parametrize("gate", [_no_slot, _breaks])
def test_a_repeat_that_ralph_could_not_run_settles_nothing(
    tmp_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate: Callable[..., None]
) -> None:
    _told_of_an_unproven_result(tmp_git_repo, tmp_path / "gate-runs.log")
    told = last_publication_gate_result(tmp_git_repo)
    monkeypatch.setattr("ralph.pipeline.publication_gate.run_declared_gate", gate)

    assert not repeat_the_gate_development_was_told_about(tmp_git_repo)
    assert last_publication_gate_result(tmp_git_repo) == told
