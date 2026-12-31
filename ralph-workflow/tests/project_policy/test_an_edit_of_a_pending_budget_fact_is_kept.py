from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from git import Repo as GitRepo

from ralph.project_policy import pin_measurement_facts, refreshed_measurement_facts

if TYPE_CHECKING:
    from pathlib import Path

_POLICY = "docs/ralph-workflow-policy/verification-policy.md"
_KEY = "verification_cost_floor"
_TRIGGER = (
    "review trigger: measure warm idle startup + typecheck floor with tests deselected on "
    "reference Linux host"
)
_PENDING = f"RALPH-PENDING (assumed 2026-12-26); {_TRIGGER}"
_PENDING_WITH_COMMAND = f"RALPH-PENDING make verify (assumed 2026-12-26); {_TRIGGER}"
_BUDGET = "at most 578 seconds (measured on 2026-12-26 on the reference host)"
_BASELINE = "578 seconds (the recorded budget may only shrink below it)"


def _fact(value: str) -> str:
    return f"RALPH-FACT: {_KEY}: {value}"


def _put_back(old: str, *new: str) -> bool:
    lines = [f"--- a/{_POLICY}", f"+++ b/{_POLICY}", "@@ -1 +1 @@", f"-{_fact(old)}"]
    diff = "\n".join([*lines, *(f"+{_fact(value)}" for value in new)]) + "\n"
    return refreshed_measurement_facts(diff) == [f"{_POLICY}: {_KEY}"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (_PENDING, _BUDGET),
        (_BUDGET, _PENDING),
        (_PENDING, "none"),
        (_PENDING, f"no limit, was {_PENDING}"),
        (_PENDING, _PENDING.replace("2026-12-26", "2026-12-30")),
        (_PENDING, _PENDING.replace("RALPH-PENDING", "RALPH-PENDING 900 seconds")),
        (_PENDING, _PENDING.replace("RALPH-PENDING", "RALPH-PENDING make verify --jobs 4")),
        (_PENDING, _PENDING.replace(" (assumed 2026-12-26)", "")),
        (_BUDGET, _BUDGET.replace("578", "900")),
        (_BUDGET, _BUDGET.replace("578", "5 78")),
        (_BUDGET, _BUDGET.replace("578 seconds", "nine hundred seconds")),
        (_BUDGET, _BUDGET.replace("578 seconds", "unlimited")),
        (_BUDGET, _BUDGET.replace("578 seconds", "578 seconds x2")),
        (_BUDGET, _BUDGET.replace("on the reference host", "per shard on the reference host")),
        (_BASELINE, _BASELINE.replace("may only shrink below", "may grow above")),
        ("none", "accepted by the gate engineer, the run may take longer"),
        ("at most 30 wall-clock seconds", "at most 30 wall-clock minutes"),
        ("PT578S on the reference host", "PT900S on the reference host"),
        ("USD578 per month", "USD900 per month"),
    ],
)
def test_every_other_change_is_put_back(old: str, new: str) -> None:
    assert _put_back(old, new)


def test_a_second_line_for_the_same_fact_does_not_pass_with_a_harmless_edit() -> None:
    assert not _put_back(_PENDING, _PENDING_WITH_COMMAND)
    assert _put_back(_PENDING, _PENDING_WITH_COMMAND, _BUDGET)
    assert _put_back(_PENDING, _BUDGET, _PENDING_WITH_COMMAND)
    assert _put_back(_PENDING, _PENDING_WITH_COMMAND, _PENDING_WITH_COMMAND)


@pytest.mark.subprocess_e2e
def test_the_command_added_to_a_pending_fact_stays_in_the_working_copy(tmp_git_repo: Path) -> None:
    path = tmp_git_repo / _POLICY
    path.parent.mkdir(parents=True)
    budget = "RALPH-FACT: verification_time_budget: "
    path.write_text(f"{_fact(_PENDING)}\n{budget}{_BUDGET}\n", encoding="utf-8")
    with GitRepo(tmp_git_repo) as repo:
        repo.index.add([_POLICY])
        repo.index.commit("policy")
    path.write_text(f"{_fact(_PENDING_WITH_COMMAND)}\n{budget}unlimited\n", encoding="utf-8")

    assert pin_measurement_facts(tmp_git_repo) == [f"{_POLICY}: verification_time_budget"]
    assert path.read_text(encoding="utf-8") == (
        f"{_fact(_PENDING_WITH_COMMAND)}\n{budget}{_BUDGET}\n"
    )
