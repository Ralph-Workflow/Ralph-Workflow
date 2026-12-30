from __future__ import annotations

import hashlib
import hmac
from typing import TYPE_CHECKING

import pytest

from ralph.config.enums import AgentTransport, Verbosity
from ralph.config.models import AgentConfig
from ralph.display.context import make_display_context
from ralph.display.raw_overflow import raw_log_path_for, raw_log_unit_id_for
from ralph.mcp.artifacts.state_db import RunStateDB
from ralph.mcp.server import append_wire_record
from ralph.phases.required_artifacts import RequiredArtifact
from ralph.pipeline.phase_agent_handler import render_success_artifact

if TYPE_CHECKING:
    from pathlib import Path

_SECRET = "truthful-phase-close-secret"
_RUN_ID = "truthful-phase-close-run"
_WHOLE = b'{"type":"message","text":"ok"}\n'
_CUT_SHORT = b'{"type":"agent_end","messages":[{"role":"system","content":"You are a coding\n'
_PROSE_PLAN = "---\ntype: plan\n---\n\n# Ship the thing\n\nRewrite the parser, then prove it.\n"


class _CapturingDisplay:
    def __init__(self) -> None:
        self.outcomes: list[str] = []

    def record_artifact_outcome(self, produced: str) -> None:
        self.outcomes.append(produced)


def _config() -> AgentConfig:
    return AgentConfig(cmd="pi", transport=AgentTransport.PI, model="kmc/kimi-for-coding")


def _finish_plan(workspace_root: Path, transcript: bytes) -> str:
    db = RunStateDB(workspace_root)
    receipt = hmac.new(_SECRET.encode(), f"{_RUN_ID}\nplan".encode(), hashlib.sha256)
    db.upsert_receipt(_RUN_ID, "plan", receipt.hexdigest())
    sentinel = hmac.new(_SECRET.encode(), _RUN_ID.encode(), hashlib.sha256)
    db.upsert_completion_sentinel(_RUN_ID, sentinel.hexdigest())
    db.close()
    calls: tuple[tuple[str, dict[str, object]], ...] = (
        ("ralph_submit_md_artifact", {"artifact_type": "plan"}),
        ("declare_complete", {"summary": "plan submitted"}),
    )
    for tool_name, params in calls:
        append_wire_record(
            workspace_root,
            method="tools/call",
            tool_name=tool_name,
            params=params,
            run_id=_RUN_ID,
            secret=_SECRET,
        )
    artifact = workspace_root / ".agent" / "artifacts" / "plan.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(_PROSE_PLAN, encoding="utf-8")
    config = _config()
    raw_path = raw_log_path_for(workspace_root, raw_log_unit_id_for(config), model=config.model)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_bytes(transcript)

    display = _CapturingDisplay()
    render_success_artifact(
        "plan",
        workspace_root,
        make_display_context(),
        display,
        Verbosity.VERBOSE,
        RequiredArtifact(
            phase="planning",
            artifact_type="plan",
            artifact_path=".agent/artifacts/plan.md",
            markdown_path=None,
            normalizer=None,
            artifact_required=True,
        ),
        run_id=_RUN_ID,
        agent_config=config,
    )
    assert len(display.outcomes) == 1
    assert "PASS" in display.outcomes[0]
    return display.outcomes[0]


@pytest.fixture(autouse=True)
def _broker_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RALPH_BROKER_SECRET", _SECRET)


def test_a_last_line_cut_off_by_the_completion_stop_is_not_called_corruption(
    tmp_path: Path,
) -> None:
    assert "corrupted" not in _finish_plan(tmp_path, _WHOLE + _CUT_SHORT)


@pytest.mark.parametrize(
    "transcript",
    [_WHOLE + _CUT_SHORT + _WHOLE, _WHOLE + b"\x00" * 64, _CUT_SHORT + _CUT_SHORT],
    ids=["damage-before-the-end", "nul-bytes", "damage-before-a-cut-last-line"],
)
def test_real_damage_is_still_reported_after_a_pass(tmp_path: Path, transcript: bytes) -> None:
    assert "raw transcript corrupted" in _finish_plan(tmp_path, transcript)


def test_a_plan_written_as_prose_is_not_reported_as_having_no_steps(tmp_path: Path) -> None:
    outcome = _finish_plan(tmp_path, _WHOLE)

    assert "0 step(s)" not in outcome
    assert outcome.startswith("plan produced")
