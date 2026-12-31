from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.display.status_bar import StatusBarModel
from ralph.pipeline.status_bar_authority import running_agent_status, show_phase_status
from ralph.project_policy.pipeline_driver import run_policy_pipeline
from ralph.project_policy.pipeline_graph import PHASE_ANALYSIS, PHASE_REMEDIATION
from ralph.project_policy.status_bar import (
    push_remediation_status_bar,
    push_review_status_bar,
    remediation_status_bar_session,
)
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests.project_policy.policy_corpus import stack

if TYPE_CHECKING:
    from pathlib import Path


class _Display:
    def __init__(self) -> None:
        self.shown: StatusBarModel | None = None

    def update_status_bar(self, model: object) -> None:
        assert isinstance(model, StatusBarModel)
        self.shown = model


def _shown(display: _Display) -> StatusBarModel:
    assert display.shown is not None
    return display.shown


def _scope(root: Path) -> WorkspaceScope:
    return WorkspaceScope(root=root, allowed_roots=frozenset({root}))


def test_the_agent_and_the_time_are_shown_before_the_first_phase_of_the_run(
    tmp_path: Path,
) -> None:
    earlier, display = _Display(), _Display()
    show_phase_status(
        earlier, StatusBarModel(workspace_root="/", phase_label="Planning", phase_style="")
    )

    with remediation_status_bar_session(display, _scope(tmp_path), clock=lambda: 7.0) as started:
        push_remediation_status_bar(
            display, _scope(tmp_path), max_attempts=4, run_started_monotonic=started
        )
        with running_agent_status(PHASE_REMEDIATION, "agy/gemini"):
            shown = _shown(display)

    assert shown.phase_label == "Policy Remediation"
    assert shown.agent_name == "agy/gemini"
    assert shown.run_started_monotonic == 7.0
    assert _shown(earlier).agent_name is None


def test_the_review_is_not_called_remediation(tmp_path: Path) -> None:
    display = _Display()

    with remediation_status_bar_session(display, _scope(tmp_path)):
        push_remediation_status_bar(display, _scope(tmp_path), max_attempts=4)
        push_review_status_bar(display, _scope(tmp_path), max_attempts=3, attempt=2)
        with running_agent_status(PHASE_ANALYSIS, "codex/gpt"):
            shown = _shown(display)

    assert (shown.phase_label, shown.outer_label) == ("Policy Review", "Review")
    assert (shown.outer_dev_iteration, shown.outer_dev_cap) == (2, 3)
    assert shown.agent_name == "codex/gpt"


def test_every_review_is_announced_before_its_agent_starts() -> None:
    steps: list[str] = []

    def agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        steps.append(phase)
        return True

    run_policy_pipeline(
        MemoryWorkspace(),
        stack(),
        [],
        invoke_agent=agent,
        entry_phase=PHASE_ANALYSIS,
        on_review_attempt=lambda attempt: steps.append(f"review {attempt}"),
    )

    assert steps == ["review 1", PHASE_ANALYSIS] * 2
