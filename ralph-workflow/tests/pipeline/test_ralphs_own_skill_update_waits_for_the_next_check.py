from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.cli.commands import run as run_module
from ralph.config.models import UnifiedConfig
from ralph.pipeline.auto_integrate import auto_integrate_after_commit
from ralph.pipeline.gate_analysis_notice import gate_notice_for_analysis
from ralph.pipeline.own_skill_commit import note_own_skill_commit
from ralph.pipeline.publication_gate import (
    PublicationGateRun,
    last_publication_gate_result,
    publication_gate_feedback,
    red_gate_planning_notice,
)
from ralph.pipeline.rebase_state import RebaseState
from ralph.policy.loader import cached_default_policy_bundle
from ralph.workspace import WorkspaceScope
from tests._scenario_git import commit_file, git

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_CONFIG = UnifiedConfig.model_validate(
    {"general": {"auto_integrate_enabled": True, "auto_integrate_target": "main"}}
)
_SKILL = ".claude/skills/submit-artifact/SKILL.md"
_SUBJECT = "chore(skills): sync baseline bundle"
_POLICY = "docs/ralph-workflow-policy/verification-policy.md"
_GREEN = PublicationGateRun(0, "3 passed\n")
_RED = PublicationGateRun(1, "[verify] FAILED: lint\n")
_NAMED = "own skill update is among the changes since the last passing check"


class _Run:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.answer = _GREEN
        self.left_behind: list[Path] = []
        self.checks = 0

    def check(self, *_: object) -> PublicationGateRun:
        self.checks += 1
        for path in self.left_behind:
            path.write_text("left behind\n", encoding="utf-8")
        return self.answer

    def land(self) -> int:
        before = self.checks
        outcome = auto_integrate_after_commit(_CONFIG, WorkspaceScope(self.root), RebaseState())
        assert outcome is not None
        assert outcome.fast_forwarded
        return self.checks - before

    def work(self, text: str) -> None:
        commit_file(self.root, "app.txt", text, "feat: work")

    def update_skills(self, text: str, path: str = _SKILL) -> None:
        commit_file(self.root, path, text, _SUBJECT)
        note_own_skill_commit(self.root, git(self.root, "rev-parse", "HEAD"))


@pytest.fixture
def run(tmp_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Run:
    git(tmp_git_repo, "checkout", "-q", "-B", "main")
    root = tmp_path / "run"
    git(tmp_git_repo, "worktree", "add", "-q", "-b", "run", str(root))
    run = _Run(root)
    monkeypatch.setattr("ralph.pipeline.publication_gate.run_declared_gate", run.check)
    commit_file(
        root,
        _POLICY,
        "RALPH-FACT: authoritative_verify_command: `make verify`\n",
        "docs: declare the gate",
    )
    return run


@pytest.fixture
def said() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda line: lines.append(str(line)), format="{message}", level="INFO")
    yield lines
    logger.remove(sink)


def test_a_landing_with_only_the_skill_update_runs_no_check_and_says_so(
    run: _Run, said: list[str]
) -> None:
    assert run.land() == 1
    passed = last_publication_gate_result(run.root)
    run.update_skills("new\n")

    assert run.land() == 0

    (line,) = [line for line in said if "left out" in line]
    assert "`make verify`" in line
    assert "only Ralph Workflow's own skill update" in line
    assert "after the next landing" in line
    assert last_publication_gate_result(run.root) == passed


def test_the_skill_update_a_start_makes_itself_waits(
    run: _Run, said: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("RALPH_DISABLE_SKILL_UPDATES", "1")
    for seed in ("auto_seed_default_gitignore", "auto_seed_default_git_exclude"):
        monkeypatch.setattr(f"ralph.config.bootstrap.{seed}", lambda _root: [])
    run.land()
    before = git(run.root, "rev-parse", "HEAD")

    run_module.sync_shipped_skills_on_pipeline_run(run.root)

    assert git(run.root, "rev-parse", "HEAD^") == before
    assert git(run.root, "status", "--porcelain") == ""
    assert run.land() == 0
    assert any("left out" in line for line in said)


def test_nobody_is_told_that_the_check_passed_on_the_update(run: _Run) -> None:
    run.land()
    assert "It passed" in gate_notice_for_analysis(run.root)
    run.update_skills("new\n")
    run.land()

    assert "no confirmed result" in gate_notice_for_analysis(run.root)


def test_the_next_landing_checks_the_update_too(run: _Run) -> None:
    run.land()
    run.update_skills("new\n")
    run.land()
    run.work("work\n")

    assert run.land() == 1


def test_a_second_update_in_a_row_does_not_postpone_the_check_again(run: _Run) -> None:
    run.land()
    run.update_skills("new\n")
    run.land()
    run.update_skills("newer\n")

    assert run.land() == 1


def test_a_red_check_names_the_update_until_a_check_passes(run: _Run) -> None:
    policy = cached_default_policy_bundle().pipeline
    run.land()
    run.update_skills("new\n")
    run.land()
    run.answer = _RED

    for text in ("first\n", "second\n"):
        run.work(text)
        run.land()
        assert _NAMED in red_gate_planning_notice(run.root)
        event = publication_gate_feedback(run.root, policy, "development_commit")
        assert event is not None
        assert _NAMED in event.detail

    run.answer = _GREEN
    run.work("repaired\n")
    run.land()
    run.answer = _RED
    run.work("broken again\n")
    run.land()
    assert _NAMED not in red_gate_planning_notice(run.root)


@pytest.mark.parametrize("lands_alone", [True, False])
def test_a_red_check_does_not_name_an_update_that_was_taken_back(
    run: _Run, lands_alone: bool
) -> None:
    run.land()
    run.update_skills("new\n")
    run.land()
    git(run.root, "revert", "--no-edit", "HEAD")
    if lands_alone:
        assert run.land() == 0
    run.answer = _RED
    run.work("work\n")

    assert run.land() == 1
    notice = red_gate_planning_notice(run.root)
    assert "make verify" in notice
    assert _NAMED not in notice


def test_an_edit_by_hand_after_the_update_was_taken_back_is_not_called_ralphs(run: _Run) -> None:
    run.land()
    run.update_skills("new\n")
    run.land()
    git(run.root, "revert", "--no-edit", "HEAD")
    run.land()
    run.answer = _RED
    commit_file(run.root, _SKILL, "by hand\n", "docs: change a skill")

    assert run.land() == 1
    assert _NAMED not in red_gate_planning_notice(run.root)


def test_work_that_lands_with_the_update_is_checked(run: _Run) -> None:
    run.land()
    run.work("work\n")
    run.update_skills("new\n")

    assert run.land() == 1


def test_another_file_in_the_commit_is_checked(run: _Run) -> None:
    run.land()
    run.update_skills("new\n", path="app.txt")

    assert run.land() == 1


def test_a_file_moved_into_a_skill_folder_is_checked(run: _Run) -> None:
    run.work("work\n")
    run.land()
    (run.root / _SKILL).parent.mkdir(parents=True)
    git(run.root, "mv", "app.txt", _SKILL)
    git(run.root, "commit", "-q", "-m", _SUBJECT)
    note_own_skill_commit(run.root, git(run.root, "rev-parse", "HEAD"))

    assert run.land() == 1


def test_a_merge_is_checked(run: _Run) -> None:
    run.land()
    git(run.root, "checkout", "-q", "-b", "side")
    commit_file(run.root, _SKILL, "new\n", _SUBJECT)
    git(run.root, "checkout", "-q", "run")
    git(run.root, "merge", "-q", "--no-ff", "-m", _SUBJECT, "side")
    note_own_skill_commit(run.root, git(run.root, "rev-parse", "HEAD"))

    assert run.land() == 1


def test_a_commit_that_only_looks_like_the_update_is_checked(run: _Run) -> None:
    run.land()
    commit_file(run.root, _SKILL, "edited by hand\n", _SUBJECT)

    assert run.land() == 1


def test_an_update_after_a_red_check_is_checked(run: _Run) -> None:
    run.answer = _RED
    run.land()
    run.update_skills("new\n")

    assert run.land() == 1


def test_a_pass_that_was_not_for_exactly_the_committed_files_does_not_count(run: _Run) -> None:
    run.left_behind = [run.root / "left-behind.txt"]
    run.land()
    run.update_skills("new\n")

    assert run.land() == 1


def test_a_pass_of_another_command_does_not_count(run: _Run) -> None:
    run.land()
    record = run.root / ".agent" / "publication_gate.json"
    record.write_text(
        record.read_text(encoding="utf-8").replace("make verify", "make lint"), encoding="utf-8"
    )
    run.update_skills("new\n")

    assert run.land() == 1
