from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    last_publication_gate_result,
)
from tests._gate_passed_before import gate_passed_before
from tests.scenarios._run_soak import (
    AgentCall,
    Interrupt,
    RunOutcome,
    SoakRun,
    assert_soak_invariant,
    git,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = [
    pytest.mark.subprocess_e2e,
    pytest.mark.required_auto_integrate_e2e,
    pytest.mark.timeout_seconds(30),
]

_OLD = "FAILED tests/test_app.py::test_old"
_NEW = "FAILED tests/test_app.py::test_new"
_PASSED_SINCE = "has passed since"


def _commit_something(soak: SoakRun) -> None:
    (soak.root / "synced.txt").write_text("synced at the start\n", encoding="utf-8")
    git(soak.root, "add", "--", "synced.txt")
    git(soak.root, "commit", "-q", "-m", "chore: sync at the start")


def _change_nothing(_soak: SoakRun) -> None:
    return


def _resumed_development_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    exit_after_the_restart: int,
    hold: Callable[[SoakRun], None] = _commit_something,
) -> tuple[SoakRun, RunOutcome, str, PublicationGateResult]:
    runs = tmp_path / "gate-runs.log"
    first_output, second_output = tmp_path / "first.txt", tmp_path / "second.txt"
    first_output.write_text(f"{_OLD}\n", encoding="utf-8")
    second_output.write_text(f"{_NEW}\n", encoding="utf-8")
    prompts: list[tuple[str, PublicationGateResult | None]] = []

    def _note_the_prompt(soak: SoakRun, call: AgentCall) -> None:
        prompts.append((call.prompt, last_publication_gate_result(soak.root)))

    soak = SoakRun(
        tmp_path,
        monkeypatch,
        gate=(
            f'`echo run >> {runs}; case "$(grep -c . {runs})" in 1) cat {first_output}; exit 1;; '
            f"2) cat {second_output}; exit {exit_after_the_restart};; esac`"
        ),
        hooks={("development", 1): _note_the_prompt},
    )
    soak.seed()
    gate_passed_before(soak.root)

    outcome = soak.interrupt_and_resume(Interrupt("agent", "development", 2), hold=hold)

    prompt, record = prompts[-1]
    assert record is not None
    return soak, outcome, prompt, record


def test_a_pass_after_a_restart_takes_the_old_failure_out_of_the_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak, outcome, prompt, record = _resumed_development_prompt(
        tmp_path, monkeypatch, exit_after_the_restart=0
    )

    assert_soak_invariant(soak, outcome)
    assert _OLD not in prompt
    assert "Publication gate" not in prompt
    assert f"has passed since, on tree {record.tree_sha[:12]} in " in prompt
    assert "Finish what is still open in the plan or was left half done." in prompt
    assert not list((soak.root / ".agent" / "tmp").glob("gate_passed_since*"))
    assert record.passed


def test_another_failure_after_a_restart_replaces_the_old_one_in_the_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak, outcome, prompt, record = _resumed_development_prompt(
        tmp_path, monkeypatch, exit_after_the_restart=1
    )

    assert_soak_invariant(soak, outcome)
    assert _OLD not in prompt
    assert _NEW in prompt
    assert _PASSED_SINCE not in prompt
    assert record.told_development
    assert record.route_backs == 1
    last_record = last_publication_gate_result(soak.root)
    assert last_record is not None
    assert last_record.passed


def test_a_restart_on_the_same_tree_keeps_the_old_failure_in_the_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak, outcome, prompt, record = _resumed_development_prompt(
        tmp_path, monkeypatch, exit_after_the_restart=0, hold=_change_nothing
    )

    assert_soak_invariant(soak, outcome)
    assert _OLD in prompt
    assert _PASSED_SINCE not in prompt
    assert not record.passed
