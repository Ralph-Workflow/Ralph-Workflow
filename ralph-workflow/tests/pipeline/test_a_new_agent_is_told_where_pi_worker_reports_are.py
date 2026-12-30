from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke import AgentInvocationError
from ralph.config.enums import AgentTransport, JsonParserType
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.phases.required_artifacts import RequiredArtifact
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.previous_agents import previous_agents_note
from ralph.policy.loader import load_policy
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory

if TYPE_CHECKING:
    from collections.abc import Iterable

_DEFAULTS_DIR = Path(__file__).resolve().parents[2] / "ralph" / "policy" / "defaults"
_LEAD = "01a2c6c8-551c-7630-aeb4-63d32bb9c426"
_PHASE = "development"


def _worker(reports: Path, run_id: str, lead: str, *, exit_code: int) -> None:
    record = {"runId": run_id, "parentSessionId": lead, "agent": "worker", "exitCode": exit_code}
    (reports / f"{run_id}_worker_meta.json").write_text(json.dumps(record), encoding="utf-8")


def _sessions_of_a_lead_with_workers(agent_dir: Path) -> Path:
    project = agent_dir / "sessions" / "--project--"
    reports = project / "subagent-artifacts"
    reports.mkdir(parents=True)
    lead = project / f"2026-12-30T11-49-07-485Z_{_LEAD}"
    lead.with_suffix(".jsonl").write_text("{}\n", encoding="utf-8")
    for run_id in ("aaaaaaaa-1", "cccccccc-3"):
        (lead / run_id).mkdir(parents=True)
    _worker(reports, "aaaaaaaa-1", _LEAD, exit_code=0)
    _worker(reports, "bbbbbbbb-2", _LEAD, exit_code=1)
    _worker(reports, "dddddddd-4", "another-lead", exit_code=0)
    (reports / "eeeeeeee-5_worker_meta.json").write_text("{", encoding="utf-8")
    return reports


def _fail_a_pi_lead(tmp_path: Path) -> None:
    def invoke(
        config: AgentConfig, prompt_file: str, *, options: object | None = None
    ) -> Iterable[object]:
        del config, prompt_file, options
        yield json.dumps({"type": "session", "version": 3, "id": _LEAD, "cwd": str(tmp_path)})
        raise AgentInvocationError("pi/minimax/M3", 1, "429 usage limit reached")

    context = make_display_context()
    _RegistryFactory._agent_config = AgentConfig(
        cmd="pi", json_parser=JsonParserType.PI, transport=AgentTransport.PI
    )
    prompt_file = tmp_path / "PROMPT.md"
    prompt_file.write_text("Do the work", encoding="utf-8")
    execute_agent_effect(
        InvokeAgentEffect(agent_name="pi/minimax/M3", phase=_PHASE, prompt_file=str(prompt_file)),
        UnifiedConfig(general=GeneralConfig(max_same_agent_retries=0)),
        make_test_pipeline_deps(
            context, bridge=_FakeMcpBridge(), registry_factory=_RegistryFactory.from_config
        ),
        WorkspaceScope(tmp_path),
        display_context=context,
        policy_bundle=load_policy(_DEFAULTS_DIR),
        invoke_agent=invoke,
        agent_invocation_error=AgentInvocationError,
        attempt_finalizer=None,
        required_artifact=RequiredArtifact(
            phase=_PHASE,
            artifact_type="development_result",
            artifact_path=".agent/artifacts/development_result.md",
            markdown_path=None,
            normalizer=None,
            artifact_required=False,
        ),
    )


def _note(tmp_path: Path) -> str:
    return previous_agents_note(
        tmp_path,
        run="",
        phase=_PHASE,
        agent="pi/glm",
        changed_paths=lambda _root: [],
        running=lambda _session: {},
    )


def test_each_worker_is_listed_with_its_outcome_and_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi"))
    reports = _sessions_of_a_lead_with_workers(tmp_path / "pi")

    _fail_a_pi_lead(tmp_path)

    note = _note(tmp_path)
    assert 'that finished, by title: "worker aaaaaaaa".' in note
    assert 'that failed, by title: "worker bbbbbbbb".' in note
    assert 'that had not finished, by title: "cccccccc".' in note
    assert "dddddddd" not in note
    assert f"`{reports}`" in note


def test_the_note_names_only_files_that_exist_and_says_how_to_open_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi"))
    _sessions_of_a_lead_with_workers(tmp_path / "pi")

    _fail_a_pi_lead(tmp_path)

    note = _note(tmp_path)
    assert "`<id>*_output.md` for one that ended" in note
    assert "`<id>*_transcript.jsonl` for one that had not finished" in note
    assert "outside the project, so open them with a shell command" in note


def test_a_lead_without_workers_mentions_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi"))

    _fail_a_pi_lead(tmp_path)

    note = _note(tmp_path)
    assert "pi/minimax/M3" in note
    assert "ubagents" not in note
