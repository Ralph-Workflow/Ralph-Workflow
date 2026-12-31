from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.config.enums import Verbosity
from ralph.config.loader import load_config
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline import checkpoint, runner
from ralph.pipeline.publication_gate import (
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
    publication_gate_feedback,
)
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle
from ralph.workspace.scope import resolve_workspace_scope
from tests._gate_passed_before import gate_passed_before
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests.scenarios._run_soak import WORK_FILE, AgentCall, SoakRun, assert_soak_invariant, git

if TYPE_CHECKING:
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_run_without_a_code_change_repeats_only_an_unproven_result": (
        "both cases now run in one repository as a sequence of real commit phases instead of a "
        "complete run each; renamed to "
        "test_commit_phases_without_a_change_repeat_only_a_result_in_doubt"
    ),
    "test_a_commit_phase_that_is_skipped_repeats_an_unproven_result": (
        "the unproven result is recorded in the commit phase that is skipped, which saves the "
        "second development round; the first result of a landing is covered by the test above"
    ),
}

pytestmark = [
    pytest.mark.subprocess_e2e,
    pytest.mark.required_auto_integrate_e2e,
    pytest.mark.timeout_seconds(30),
]

_COMMIT_PHASE = "development_commit"
_OUT_OF_TIME = "[DEADLINE REACHED] budget of 5s exceeded"
_UNPROVEN = "[DEADLINE REACHED]"
_KNOWN_FAILURE = "FAILED tests/test_app.py::test_total"


def _after_the_commit_phase(root: Path, monkeypatch: pytest.MonkeyPatch) -> PipelineState:
    monkeypatch.chdir(root)
    monkeypatch.delenv("RALPH_WORKSPACE", raising=False)
    scope = resolve_workspace_scope(root)
    context = make_display_context()
    after = runner.run_pipeline_step(
        state=PipelineState(phase=_COMMIT_PHASE),
        policy_bundle=cached_default_policy_bundle(),
        workspace_scope=scope,
        config=load_config(None, {}, workspace_scope=scope),
        display=ParallelDisplay(context, workspace_root=root),
        display_context=context,
        verbosity=Verbosity.QUIET,
        registry=MagicMock(),
        pipeline_subscriber=None,
        pipeline_deps=dataclasses.replace(
            make_test_pipeline_deps(context),
            auto_integrate_resolver=None,
            commit_effect_executor=None,
            has_uncommitted_changes=None,
        ),
    )
    assert isinstance(after, PipelineState)
    return after


def _commit_work(soak: SoakRun, value: int) -> None:
    (soak.root / WORK_FILE).write_text(f"VALUE = {value}\n", encoding="utf-8")
    (soak.root / ".gitignore").write_text(".agent/\ncheckpoint.json\n", encoding="utf-8")
    git(soak.root, "add", "--", WORK_FILE, ".gitignore")
    git(soak.root, "commit", "-q", "-m", f"feat: work {value}")


def test_commit_phases_without_a_change_repeat_only_a_result_in_doubt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = tmp_path / "gate-runs.log"
    soak = SoakRun(
        tmp_path,
        monkeypatch,
        gate=(
            f"`echo run >> {runs}; case \"$(grep -c . {runs})\" in 1) echo '{_UNPROVEN}'; exit 3;; "
            f"2) exit 0;; 3) echo '{_OUT_OF_TIME}'; exit 3;; *) echo '{_KNOWN_FAILURE}'; exit 1;; esac`"
        ),
    )
    soak.seed()
    gate_passed_before(soak.root)
    seen: list[tuple[bool, int, bool, int]] = []

    for work in (1, None, 2, None, None):
        if work is not None:
            _commit_work(soak, work)
        after = _after_the_commit_phase(soak.root, monkeypatch)
        record = last_publication_gate_result(soak.root)
        assert record is not None
        gate_runs = len(runs.read_text(encoding="utf-8").splitlines())
        sent_back = after.phase == "development"
        seen.append((sent_back, gate_runs, record.passed, record.route_backs))

    assert seen == [
        (True, 1, False, 1),
        (False, 2, True, 0),
        (True, 3, False, 1),
        (True, 4, False, 2),
        (False, 4, False, 2),
    ]
    assert soak.target_sha() == git(soak.root, "rev-parse", "HEAD")


def _skip_with_an_unproven_result_on_the_landed_tree(soak: SoakRun, _call: AgentCall) -> bool:
    git(soak.root, "checkout", "--", WORK_FILE)
    git(soak.primary, "merge", "-q", "--ff-only", "feature")
    gate_passed_before(soak.root)
    check_publication_gate(
        soak.root, "HEAD", runner=lambda *_: PublicationGateRun(3, f"{_UNPROVEN}\n")
    )
    policy = cached_default_policy_bundle().pipeline
    assert publication_gate_feedback(soak.root, policy, _COMMIT_PHASE) is not None
    (soak.root / "gate-ok").unlink(missing_ok=True)
    (soak.root / ".agent" / "artifacts" / "commit_message.md").write_text(
        "---\ntype: skip\nreason: The change was taken back.\n---\n", encoding="utf-8"
    )
    return True


def test_a_commit_phase_that_is_skipped_repeats_an_unproven_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    phases = tmp_path / "gate-phases.log"
    saved_phase = 'grep -om1 \'"phase": *"[a-z_]*"\' ' + str(
        checkpoint.run_state_path(tmp_path / "wt")
    )
    soak = SoakRun(
        tmp_path,
        monkeypatch,
        gate=f"`{saved_phase} | tr -d ' ' >> {phases}`",
        hooks={(_COMMIT_PHASE, 1): _skip_with_an_unproven_result_on_the_landed_tree},
    )
    soak.seed()

    outcome = soak.run()

    assert_soak_invariant(soak, outcome)
    assert outcome.phases.count(_COMMIT_PHASE) == 1, outcome.describe()
    assert phases.read_text(encoding="utf-8").splitlines() == [f'"phase":"{_COMMIT_PHASE}"']
    record = last_publication_gate_result(soak.root)
    assert record is not None
    assert record.passed
