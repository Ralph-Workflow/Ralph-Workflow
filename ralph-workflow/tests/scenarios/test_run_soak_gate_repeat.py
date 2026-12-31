from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.pipeline import checkpoint
from ralph.pipeline.publication_gate import last_publication_gate_result
from tests._gate_passed_before import gate_passed_before
from tests.plan_fixtures import development_result_markdown
from tests.scenarios._run_soak import WORK_FILE, AgentCall, SoakRun, assert_soak_invariant, git

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    pytest.mark.subprocess_e2e,
    pytest.mark.required_auto_integrate_e2e,
    pytest.mark.timeout_seconds(30),
]


def _change_nothing(soak: SoakRun, _call: AgentCall) -> bool:
    (soak.root / ".agent" / "artifacts" / "development_result.md").write_text(
        development_result_markdown("example"), encoding="utf-8"
    )
    return True


@pytest.mark.parametrize(
    ("first_output", "gate_runs", "passes_in_the_end"),
    [
        pytest.param("[DEADLINE REACHED] budget of 5s exceeded", 2, True, id="unproven"),
        pytest.param("FAILED tests/test_app.py::test_total", 1, False, id="a-known-failure"),
    ],
)
def test_a_run_without_a_code_change_repeats_only_an_unproven_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first_output: str,
    gate_runs: int,
    passes_in_the_end: bool,
) -> None:
    runs = tmp_path / "gate-runs.log"
    soak = SoakRun(
        tmp_path,
        monkeypatch,
        gate=(
            f"`echo run >> {runs}; "
            f'if [ "$(grep -c . {runs})" -eq 1 ]; then echo "{first_output}"; exit 3; fi`'
        ),
        hooks={("development", nth): _change_nothing for nth in range(2, 9)},
    )
    soak.seed()
    gate_passed_before(soak.root)

    outcome = soak.run()

    assert_soak_invariant(soak, outcome)
    assert outcome.phases.count("development") == 2, outcome.describe()
    assert runs.read_text(encoding="utf-8").splitlines() == ["run"] * gate_runs
    record = last_publication_gate_result(soak.root)
    assert record is not None
    assert record.passed is passes_in_the_end
    assert record.route_backs == (0 if passes_in_the_end else 1)


def _take_the_change_back_and_skip(soak: SoakRun, _call: AgentCall) -> bool:
    git(soak.root, "checkout", "--", WORK_FILE)
    (soak.root / "gate-ok").unlink()
    (soak.root / ".agent" / "artifacts" / "commit_message.md").write_text(
        "---\ntype: skip\nreason: The change was taken back.\n---\n", encoding="utf-8"
    )
    return True


def test_a_commit_phase_that_is_skipped_repeats_an_unproven_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = tmp_path / "gate-runs.log"
    phases = tmp_path / "gate-phases.log"
    saved_phase = 'grep -om1 \'"phase": *"[a-z_]*"\' ' + str(
        checkpoint.run_state_path(tmp_path / "wt")
    )
    soak = SoakRun(
        tmp_path,
        monkeypatch,
        gate=(
            f"`echo run >> {runs}; {saved_phase} | tr -d ' ' >> {phases}; "
            f'if [ "$(grep -c . {runs})" -eq 1 ]; then echo "[DEADLINE REACHED]"; exit 3; fi`'
        ),
        hooks={
            ("development_commit", 2): _take_the_change_back_and_skip,
        },
    )
    soak.seed()
    gate_passed_before(soak.root)

    outcome = soak.run()

    assert_soak_invariant(soak, outcome)
    assert outcome.phases.count("development_commit") == 2, outcome.describe()
    assert phases.read_text(encoding="utf-8").splitlines() == ['"phase":"development_commit"'] * 2
    assert runs.read_text(encoding="utf-8").splitlines() == ["run"] * 2
    record = last_publication_gate_result(soak.root)
    assert record is not None
    assert record.passed
