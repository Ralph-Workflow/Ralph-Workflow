from __future__ import annotations

from io import StringIO
from typing import TYPE_CHECKING

import pytest
from loguru import logger
from rich.console import Console

from ralph.config.enums import Verbosity
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.mcp.artifacts.markdown import parse_and_validate
from ralph.mcp.artifacts.markdown.specs.design_verdict import (
    DESIGN_VERDICT_SPEC,
    active_run_diagnostics,
)
from ralph.mcp.tools.md_artifact import handle_submit_md_artifact
from ralph.pipeline.phase_transition import emit_phase_transition_if_changed
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.fs import FsWorkspace
from tests._artifact_format_docs_mock_session import MockSession
from tests._artifact_format_docs_mock_workspace import MockWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_DRAFT = ".agent/artifacts/.design_verdict.draft.md"
_HANDLES = (
    "before_handles: ralph://media/11111111-1111-1111-1111-111111111111\n"
    "after_handles: ralph://media/22222222-2222-2222-2222-222222222222\n"
)


@pytest.fixture
def shown() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(
        lines.append,
        level="WARNING",
        format="{message}",
        filter=lambda record: "design review" in record["message"],
    )
    yield lines
    logger.remove(sink)


def _submit(root: Path, *, handles: str = "", intent: str = "Keep the header aligned.") -> bool:
    document = (
        "---\ntype: design_verdict\njudgement_tier: deterministic\n---\n"
        "## Capture Provenance\nrun_id: run-1\ntarget: /start\nbefore_id: before\n"
        f"after_id: after\ncell_ids: cap-1\nverdict_id: verdict-1\n{handles}"
        f"## Design Intent\n- [I-1] {intent}\n"
        "## Verdict\n- [V-1] pass | The header is aligned.\n"
        "## Findings\n- [F-1] cap-1 | 0,0,1,1 | alignment | info | Nothing blocks.\n"
    )
    result = handle_submit_md_artifact(
        MockSession(session_id="run-1"),
        MockWorkspace(root),
        {"artifact_type": "design_verdict", "content": document},
    )
    return not result.is_error


def _move(
    root: Path, ended: str, following: str, *, verbosity: Verbosity = Verbosity.VERBOSE
) -> None:
    console = Console(file=StringIO(), force_terminal=False, width=200, color_system=None)
    display = ParallelDisplay(make_display_context(console=console, env={}), workspace_root=root)
    emit_phase_transition_if_changed(
        display,
        ended,
        PipelineState(phase=following),
        verbosity=verbosity,
        pipeline_policy=cached_default_policy_bundle().pipeline,
    )


def _analysis_prompt(root: Path) -> str:
    policy = cached_default_policy_bundle()
    workspace = FsWorkspace(root)
    workspace.write("PROMPT.md", "implement the feature")
    workspace.write(".agent/PLAN.md", "# Plan\n")
    workspace.write(".agent/artifacts/plan.md", "# Plan\n")
    path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase="development_analysis",
            workspace=workspace,
            pipeline_policy=policy.pipeline,
            session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
            workspace_root=root,
        ),
        PromptPhaseOptions(artifacts_policy=policy.artifacts),
    )
    return workspace.read(path)


@pytest.mark.parametrize("verbosity", [Verbosity.VERBOSE, Verbosity.QUIET])
def test_a_refused_review_is_named_when_development_ends(
    tmp_path: Path, shown: list[str], verbosity: Verbosity
) -> None:
    _move(tmp_path, "planning_analysis", "development")
    assert not _submit(tmp_path)

    _move(tmp_path, "development", "development_commit_review", verbosity=verbosity)

    [line] = shown
    assert f"development: design review started but not submitted; draft: {_DRAFT}" in line
    assert "error: DV012 design verdict requires non-empty before_handles" in line


def test_the_analysis_hears_of_the_refused_review(tmp_path: Path) -> None:
    assert not _submit(tmp_path, intent="Read the CSS.")

    prompt = _analysis_prompt(tmp_path)

    assert "## DESIGN REVIEW NOT SUBMITTED" in prompt
    assert "error: DV008" in prompt
    assert "blocks neither landing nor pushing" in prompt


@pytest.mark.parametrize("refused_first", [True, False])
def test_a_submitted_review_needs_no_notice(
    tmp_path: Path, shown: list[str], refused_first: bool
) -> None:
    if refused_first:
        assert not _submit(tmp_path)
    assert _submit(tmp_path, handles=_HANDLES)

    _move(tmp_path, "development", "development_commit_review")

    assert shown == []
    assert "DESIGN REVIEW NOT SUBMITTED" not in _analysis_prompt(tmp_path)


def test_without_a_draft_there_is_no_notice(tmp_path: Path, shown: list[str]) -> None:
    _move(tmp_path, "development", "development_commit_review")

    assert shown == []
    assert "DESIGN REVIEW NOT SUBMITTED" not in _analysis_prompt(tmp_path)


def test_only_a_draft_of_this_phase_is_named(tmp_path: Path, shown: list[str]) -> None:
    assert not _submit(tmp_path)
    _move(tmp_path, "development", "development_commit_review")
    assert len(shown) == 1

    _move(tmp_path, "development_analysis", "development")
    _move(tmp_path, "development", "development_commit_review")

    assert len(shown) == 1
    assert "DESIGN REVIEW NOT SUBMITTED" not in _analysis_prompt(tmp_path)

    _move(tmp_path, "development_analysis", "development")
    assert not _submit(tmp_path, intent="Keep the footer aligned.")
    _move(tmp_path, "development", "development_commit_review")

    assert len(shown) == 2


def test_a_red_gate_after_the_commit_does_not_make_the_draft_an_earlier_one(
    tmp_path: Path, shown: list[str]
) -> None:
    _move(tmp_path, "planning_analysis", "development")
    assert not _submit(tmp_path)
    _move(tmp_path, "development", "development_commit_review")

    _move(tmp_path, "development_commit", "development")

    assert "## DESIGN REVIEW NOT SUBMITTED" in _analysis_prompt(tmp_path)
    _move(tmp_path, "development", "development_commit_review")
    assert len(shown) == 2


def test_errors_that_are_not_shown_are_counted(tmp_path: Path) -> None:
    draft = tmp_path / _DRAFT
    draft.parent.mkdir(parents=True)
    draft.write_text("---\ntype: design_verdict\n---\n", encoding="utf-8")
    _, diagnostics = parse_and_validate(draft.read_text(encoding="utf-8"), DESIGN_VERDICT_SPEC)
    errors = [item for item in diagnostics if item.severity == "error"]
    errors += active_run_diagnostics(draft.read_text(encoding="utf-8"))
    assert len(errors) > 3

    assert f"; and {len(errors) - 3} more." in _analysis_prompt(tmp_path)


def test_other_phases_do_not_repeat_the_notice(tmp_path: Path, shown: list[str]) -> None:
    assert not _submit(tmp_path)

    _move(tmp_path, "development_commit_review", "development_commit")
    _move(tmp_path, "development_commit", "development_analysis")

    assert shown == []
