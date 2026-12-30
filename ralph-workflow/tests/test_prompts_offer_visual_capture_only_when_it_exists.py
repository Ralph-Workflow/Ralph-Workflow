from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.policy.loader import load_policy
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH
from ralph.workspace.memory import MemoryWorkspace

if TYPE_CHECKING:
    from ralph.policy.models import PolicyBundle

_POLICY = """\
RALPH-FACT: design_capture_command: make visual-capture
RALPH-FACT: design_target: app
RALPH-FACT: narrow_viewport: 375x812
RALPH-FACT: wide_viewport: 1440x900
RALPH-FACT: themes: light,dark
RALPH-FACT: states: default,empty,loading,error,overflow
"""


@pytest.fixture(scope="module")
def policy() -> PolicyBundle:
    import ralph.policy

    return load_policy(Path(ralph.policy.__file__).parent / "defaults")


def _development_prompt(root: Path, policy: PolicyBundle) -> str:
    workspace = MemoryWorkspace(root=str(root))
    workspace.write("PROMPT.md", "Improve the main screen")
    workspace.write(".agent/PLAN.md", "# Plan\n\nImprove the main screen.\n")
    path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase="development",
            workspace=workspace,
            pipeline_policy=policy.pipeline,
            session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
            workspace_root=root,
        ),
        PromptPhaseOptions(artifacts_policy=policy.artifacts, previous_phase=None),
    )
    return workspace.read(path)


def _declare(root: Path, text: str) -> None:
    path = root / DESIGN_SYSTEM_POLICY_RELPATH
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")


def test_a_project_without_a_capture_policy_is_not_sent_after_a_missing_tool(
    tmp_path: Path, policy: PolicyBundle
) -> None:
    prompt = _development_prompt(tmp_path, policy)

    assert "media.capture" not in prompt
    assert "capture_id" not in prompt
    assert "Visual review" in prompt
    assert "own capture or preview command" in prompt


def test_a_capture_policy_ralph_cannot_use_does_not_promise_the_tool(
    tmp_path: Path, policy: PolicyBundle
) -> None:
    _declare(tmp_path, "# Design system\n\nNo capture command yet.\n")

    assert "media.capture" not in _development_prompt(tmp_path, policy)


def test_a_project_with_a_capture_policy_keeps_the_full_visual_lane(
    tmp_path: Path, policy: PolicyBundle
) -> None:
    _declare(tmp_path, _POLICY)

    prompt = _development_prompt(tmp_path, policy)

    assert "  - media.capture" in prompt
    assert "server-minted `capture_id`" in prompt
    assert "own capture or preview command" not in prompt


def test_the_prompt_says_how_to_open_a_media_link(tmp_path: Path, policy: PolicyBundle) -> None:
    prompt = _development_prompt(tmp_path, policy)

    (line,) = [line for line in prompt.splitlines() if "ralph://media/..." in line]
    assert "by passing it as `path` to `read_media`" in line
    assert "file-reading tools cannot open it" in line
