from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.phases.agent_commit_fold import AGENT_WORK_STOPPED_REF
from tests._gate_passed_before import gate_passed_before
from tests.scenarios._run_soak import (
    TARGET,
    AgentCall,
    Interrupt,
    SoakRun,
    assert_interrupted,
    assert_soak_invariant,
    git,
)

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    pytest.mark.subprocess_e2e,
    pytest.mark.required_auto_integrate_e2e,
    pytest.mark.timeout_seconds(30),
]

_SUBJECT = "feat(play): the agent committed this itself"


def _agent_commits(soak: SoakRun, _call: AgentCall) -> None:
    (soak.root / "agent.txt").write_text("from the agent\n", encoding="utf-8")
    git(soak.root, "add", "--", "agent.txt")
    git(soak.root, "commit", "-q", "-m", _SUBJECT)


def test_agent_commits_reach_the_target_only_through_review_gate_and_commit_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, str] = {}

    def at_review(soak: SoakRun, _call: AgentCall) -> None:
        seen["target"] = soak.target_sha()
        seen["log"] = git(soak.root, "log", "--format=%s")

    def at_commit(soak: SoakRun, call: AgentCall) -> None:
        name = ".agent/tmp/agent_commit_subjects.md"
        seen["prompt"] = call.prompt
        seen["subjects"] = (soak.root / name).read_text(encoding="utf-8")

    runs = tmp_path / "gate-runs.log"
    soak = SoakRun(
        tmp_path,
        monkeypatch,
        gate=f"`echo run >> {runs}`",
        hooks={
            ("development", 1): _agent_commits,
            ("development_commit_review", 1): at_review,
            ("development_commit", 1): at_commit,
        },
    )
    soak.seed()
    gate_passed_before(soak.root)
    seeded = soak.target_sha()

    outcome = soak.run()

    assert_soak_invariant(soak, outcome)
    assert seen["target"] == seeded
    assert _SUBJECT not in seen["log"]
    assert ".agent/tmp/agent_commit_subjects.md" in seen["prompt"]
    assert _SUBJECT in seen["subjects"]
    assert runs.read_text(encoding="utf-8").splitlines() == ["run"]
    assert _SUBJECT not in git(soak.primary, "log", "--format=%s", TARGET)
    assert git(soak.primary, "show", f"{TARGET}:agent.txt") == "from the agent"
    assert not (soak.root / ".agent/tmp/agent_commit_subjects.md").exists()


def _agent_commits_again(soak: SoakRun, _call: AgentCall) -> None:
    (soak.root / "later.txt").write_text("later", encoding="utf-8")
    git(soak.root, "add", "--", "later.txt")
    git(soak.root, "commit", "-q", "-m", "feat: agent step after the resume")


@pytest.mark.parametrize("cli", [False, True])
def test_agent_commits_of_an_interrupted_development_are_still_reviewed_after_a_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli: bool
) -> None:
    seen: list[str] = []
    prompts: list[str] = []

    def killed_after_committing(soak: SoakRun, call: AgentCall) -> None:
        _agent_commits(soak, call)
        raise KeyboardInterrupt

    def resumed(soak: SoakRun, call: AgentCall) -> None:
        seen.append(git(soak.primary, "log", "--format=%s", TARGET))
        prompts.append(call.prompt)

    soak = SoakRun(tmp_path, monkeypatch, hooks={("development", 1): killed_after_committing})
    soak.seed()
    first = soak.run()
    assert first.exit_code == 130, first.describe()
    soak.hooks = {("development", 1): resumed, ("development_commit_review", 1): resumed}

    outcome = soak.resume(cli=cli)

    assert_soak_invariant(soak, outcome)
    assert _SUBJECT not in git(soak.primary, "log", "--format=%s", TARGET)
    assert git(soak.primary, "show", f"{TARGET}:agent.txt") == "from the agent"
    assert [_SUBJECT in log for log in seen] == [False, False], outcome.describe()
    assert "the run was stopped while it was working" in prompts[0]
    assert "which does not contain it" in prompts[0]
    assert "older than HEAD" not in prompts[0]
    changed = next(line for line in prompts[0].splitlines() if "by any agent" in line)
    assert "`agent.txt`" in changed


def test_a_run_interrupted_before_the_commit_review_keeps_the_folded_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = SoakRun(tmp_path, monkeypatch, hooks={("development", 1): _agent_commits})
    soak.seed()
    first = soak.run(interrupt_at=Interrupt("agent", "development_commit_review"))
    assert_interrupted(first)

    outcome = soak.resume()

    assert_soak_invariant(soak, outcome)
    assert _SUBJECT not in git(soak.primary, "log", "--format=%s", TARGET)
    assert git(soak.primary, "show", f"{TARGET}:agent.txt") == "from the agent"


@pytest.mark.parametrize("killed", [False, True], ids=["stopped", "killed"])
def test_a_commit_by_hand_between_stop_and_resume_lands_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, killed: bool
) -> None:
    prompts: list[str] = []

    def stopped_after_committing(soak: SoakRun, call: AgentCall) -> None:
        _agent_commits(soak, call)
        raise KeyboardInterrupt

    def resumed(soak: SoakRun, call: AgentCall) -> None:
        prompts.append(call.prompt)
        _agent_commits_again(soak, call)

    soak = SoakRun(tmp_path, monkeypatch, hooks={("development", 1): stopped_after_committing})
    soak.seed()
    first = soak.run()
    assert first.exit_code == 130, first.describe()
    if killed:
        git(soak.root, "update-ref", "-d", AGENT_WORK_STOPPED_REF)
    (soak.root / "by-hand.txt").write_text("by hand", encoding="utf-8")
    git(soak.root, "add", "--", "by-hand.txt")
    git(soak.root, "commit", "-q", "-m", "docs: written by hand", "-m", "The full reason.")
    soak.hooks = {("development", 1): resumed}

    outcome = soak.resume(cli=True)

    assert_soak_invariant(soak, outcome)
    landed = git(soak.primary, "log", "--format=%B", TARGET)
    assert "docs: written by hand\n\nThe full reason." in landed
    assert _SUBJECT in landed
    assert "feat: agent step after the resume" not in landed
    assert git(soak.primary, "show", f"{TARGET}:later.txt") == "later"
    assert "what is recorded above is older than HEAD" in prompts[0]
