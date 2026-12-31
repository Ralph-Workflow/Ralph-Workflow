from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.scenarios._run_soak import (
    AgentCall,
    Interrupt,
    SoakRun,
    assert_soak_invariant,
    git,
)

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    pytest.mark.required_auto_integrate_e2e,
    pytest.mark.timeout_seconds(30),
]

_EDITED = (".agent/PLAN.md", ".agent/mcp-notes.toml")
_LOG = ".agent/raw/claude.log"
_STAGED = ".agent/user.toml"


def _write(root: Path, name: str, text: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")


def _track_agent_files(soak: SoakRun) -> None:
    names = [*_EDITED, _LOG, _STAGED]
    for name in names:
        _write(soak.primary, name, "tracked\n")
    git(soak.primary, "add", "--force", "--", *names)
    git(soak.primary, "commit", "-q", "-m", "track agent files")
    git(soak.root, "merge", "-q", "--ff-only", "main")


def _edit_agent_files_and_move_the_target(soak: SoakRun, _call: AgentCall) -> None:
    for name in _EDITED:
        _write(soak.root, name, "edited in the run\n")
    _write(soak.root, _STAGED, "staged by the user\n")
    git(soak.root, "add", "--force", "--", _STAGED)
    soak.move_target("docs/target.md", "target\n", "target adds a doc")


def _staged(root: Path) -> list[str]:
    return git(root, "diff", "--cached", "--name-status").splitlines()


@pytest.mark.parametrize(
    "interrupts",
    [
        (),
        (
            Interrupt("agent", "development_commit_review"),
            Interrupt("agent", "development_commit"),
            Interrupt("step", "development_final_commit_review"),
        ),
    ],
)
def test_a_run_that_edits_tracked_agent_files_commits_and_lands_even_after_a_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interrupts: tuple[Interrupt, ...]
) -> None:
    soak = SoakRun(
        tmp_path,
        monkeypatch,
        hooks={("development", 1): _edit_agent_files_and_move_the_target},
    )
    soak.seed()
    _track_agent_files(soak)

    def only_a_log_may_be_untracked(stopped: SoakRun) -> None:
        deleted = [line for line in _staged(stopped.root) if line.startswith("D")]
        assert deleted in ([], [f"D\t{_LOG}"])
        if deleted:
            assert (stopped.root / _LOG).read_text() == "tracked\n"

    outcome = (
        soak.interrupt_and_resume(*interrupts, cli=True, hold=only_a_log_may_be_untracked)
        if interrupts
        else soak.run()
    )

    assert_soak_invariant(soak, outcome)
    assert outcome.phases.count("development_commit_review") <= 1
    assert not any("COMMIT_TREE_SHA_MISMATCH" in line for line in outcome.observer.trail)
    head = git(soak.root, "rev-parse", "HEAD")
    assert head == soak.target_sha()
    assert git(soak.root, "log", "-1", "--format=%s") == "feat: soak change 1"
    for name in (*_EDITED, _STAGED):
        assert git(soak.root, "show", f"{head}:{name}") == "tracked"
    assert (soak.root / ".agent/mcp-notes.toml").read_text() == "edited in the run\n"
    assert (soak.root / _STAGED).read_text() == "staged by the user\n"
    assert all((soak.root / name).exists() for name in _EDITED)


def test_a_fresh_start_tracks_again_what_a_stopped_review_untracked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged_in_planning: list[list[str]] = []

    def note(soak: SoakRun, _call: AgentCall) -> None:
        staged_in_planning.append(_staged(soak.root))

    soak = SoakRun(tmp_path, monkeypatch, hooks={("planning", 1): note})
    soak.seed()
    _track_agent_files(soak)
    git(soak.root, "rm", "-q", "--cached", "--", _LOG, _EDITED[0])

    soak.run(interrupt_at=Interrupt("agent", "planning_analysis"))

    assert staged_in_planning == [[]]
