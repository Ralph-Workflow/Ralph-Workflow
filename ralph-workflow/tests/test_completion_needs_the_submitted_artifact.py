from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.agents.completion_signals import completion_signals_terminal, evaluate_completion
from ralph.agents.execution_state import OpenCodeExecutionStrategy
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import ProcessReaderCtx, read_lines_from_process
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.mcp.protocol.env import MCP_SESSION_ENV
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.lifecycle import McpServerError, session_payload_json
from ralph.mcp.server.runtime_session import FileBackedSession, session_from_env
from ralph.mcp.tools.coordination import handle_declare_complete
from ralph.mcp.tools.md_artifact import handle_submit_md_artifact, handle_verify_md_artifact
from ralph.phases.required_artifacts import RequiredArtifact, resolve_phase_required_artifact
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.policy.loader import load_policy
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ralph.mcp.tools.tool_result import ToolResult

_DEFAULT_POLICY = Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults"
_RUN_ID = "run-1"
_SPEC = """---
type: product_spec
---
## Title
- [T1] Title
## Scope
- [S1] Scope
## Goals
- [G1] Goal
## Users
- [U1] Agents
## Success Criteria
- [C1] Submitted before the end
"""


def _session(
    required: str | None = "product_spec", broker_secret: str | None = None
) -> AgentSession:
    return AgentSession(
        session_id="planning-1",
        run_id=_RUN_ID,
        drain="planning",
        capabilities={"artifact.submit", "artifact.plan_read", "artifact.plan_write"},
        required_artifact_type=required,
        broker_secret=broker_secret,
    )


def _text(result: ToolResult) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)


def _declare(session: object, root: Path) -> ToolResult:
    return handle_declare_complete(
        session, FsWorkspace(root), {"summary": "Plan submitted"}, now_fn=lambda: 1
    )


def _is_terminal(root: Path) -> bool:
    signals = evaluate_completion(
        root,
        required_artifact=RequiredArtifact(
            phase="planning",
            artifact_type="product_spec",
            artifact_path=".agent/artifacts/product_spec.md",
            markdown_path=None,
            normalizer=None,
        ),
        run_id=_RUN_ID,
    )
    return completion_signals_terminal(signals)


def _params() -> dict[str, object]:
    return {"artifact_type": "product_spec", "content": _SPEC}


def test_a_checked_but_unsubmitted_artifact_does_not_complete_the_task(tmp_path: Path) -> None:
    session = _session()
    assert not handle_verify_md_artifact(session, FsWorkspace(tmp_path), _params()).is_error

    result = _declare(session, tmp_path)

    text = _text(result)
    assert result.is_error is True
    assert "Task declared complete" not in text
    assert "'product_spec' has not been submitted" in text
    assert "`ralph_submit_md_artifact`" in text
    assert "`declare_complete` again" in text


def test_a_refused_declaration_does_not_end_the_phase_once_the_artifact_arrives(
    tmp_path: Path,
) -> None:
    session = _session()
    assert _declare(session, tmp_path).is_error
    assert not handle_submit_md_artifact(session, FsWorkspace(tmp_path), _params()).is_error

    assert not _is_terminal(tmp_path)

    assert not _declare(session, tmp_path).is_error
    assert _is_terminal(tmp_path)


class _LiveAgent:
    pid = 999_999
    stderr = None
    returncode: int | None = None

    def __init__(self, stdout: Iterator[str]) -> None:
        self.stdout = stdout
        self.stopped = threading.Event()

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self, grace_period_s: float | None = None, **_kwargs: object) -> None:
        del grace_period_s
        self.stopped.set()

    def has_live_descendants(self) -> bool:
        return False

    def descendant_snapshot(self) -> tuple[int, float]:
        return (0, 0.0)

    def __enter__(self) -> _LiveAgent:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_an_agent_refused_before_its_submission_works_on_until_it_declares_again(
    tmp_path: Path,
) -> None:
    session = _session()
    clock = FakeClock()
    asked = threading.Event()
    stopped_while_working: list[bool] = []

    def is_terminal() -> bool:
        over = _is_terminal(tmp_path)
        asked.set()
        return over

    def stdout() -> Iterator[str]:
        assert _declare(session, tmp_path).is_error
        assert not handle_submit_md_artifact(session, FsWorkspace(tmp_path), _params()).is_error
        for step in range(4):
            yield f"work {step}\n"
            clock.advance(10.0)
            for _ in range(2):
                asked.clear()
                asked.wait(timeout=1.0)
            stopped_while_working.append(agent.stopped.is_set())
        assert not _declare(session, tmp_path).is_error
        yield "declared\n"
        assert agent.stopped.wait(timeout=2.0)

    agent = _LiveAgent(stdout())
    ctx = ProcessReaderCtx(
        config=AgentConfig(cmd="opencode", transport=AgentTransport.OPENCODE),
        policy=TimeoutPolicy(
            idle_timeout_seconds=300.0,
            max_session_seconds=300.0,
            idle_poll_interval_seconds=0.01,
            drain_window_seconds=0.0,
        ),
        execution_strategy=OpenCodeExecutionStrategy(),
        completion_is_terminal=is_terminal,
    )

    lines = list(read_lines_from_process(agent, ctx=ctx, _clock=clock))

    assert stopped_while_working == [False] * 4
    assert lines[:4] == [f"work {step}\n" for step in range(4)]
    assert agent.stopped.is_set()


@pytest.mark.parametrize("broker_secret", [None, "secret"])
def test_the_same_session_completes_after_the_submission(
    tmp_path: Path, broker_secret: str | None
) -> None:
    session = _session(broker_secret=broker_secret)
    assert _declare(session, tmp_path).is_error is True

    submitted = handle_submit_md_artifact(session, FsWorkspace(tmp_path), _params())

    assert submitted.is_error is False
    result = _declare(session, tmp_path)
    assert result.is_error is False
    assert _text(result).startswith("Task declared complete:")


def test_an_artifact_of_another_run_does_not_count(tmp_path: Path) -> None:
    earlier = _session()
    earlier.run_id = "run-0"
    handle_submit_md_artifact(earlier, FsWorkspace(tmp_path), _params())

    assert _declare(_session(), tmp_path).is_error is True


def test_an_agent_that_cannot_submit_completes_with_the_fallback_file(tmp_path: Path) -> None:
    session = _session()
    refused = _text(_declare(session, tmp_path))
    fallback = ".agent/tmp/product_spec.md"
    assert f"`{fallback}`" in refused
    (tmp_path / fallback).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / fallback).write_text(_SPEC, encoding="utf-8")

    assert _declare(session, tmp_path).is_error is False

    signals = evaluate_completion(
        tmp_path,
        required_artifact=RequiredArtifact(
            phase="planning",
            artifact_type="product_spec",
            artifact_path=".agent/artifacts/product_spec.md",
            markdown_path=None,
            normalizer=None,
        ),
        run_id=_RUN_ID,
    )
    assert completion_signals_terminal(signals)


def test_a_session_without_a_required_artifact_completes_at_once(tmp_path: Path) -> None:
    result = _declare(_session(required=None), tmp_path)

    assert result.is_error is False


def test_the_next_step_names_the_tools_as_the_client_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RALPH_MCP_TOOL_NAME_PREFIX", "ralph_")

    text = _text(_declare(_session(), tmp_path))

    assert "`ralph_ralph_submit_md_artifact`" in text
    assert "`ralph_declare_complete` again" in text


@pytest.mark.parametrize("required", ["plan", None])
def test_the_tool_server_learns_the_required_artifact(tmp_path: Path, required: str | None) -> None:
    payload = session_payload_json(_session(required=required))
    session_file = tmp_path / "session.json"
    session_file.write_text(payload, encoding="utf-8")

    from_file = FileBackedSession(session_file, workspace_root=tmp_path)
    from_env = session_from_env({str(MCP_SESSION_ENV): payload})

    assert from_file.required_artifact_type == required
    assert isinstance(from_env, AgentSession)
    assert from_env.required_artifact_type == required


@pytest.mark.parametrize("content", [_SPEC, "---\ntype: product_spec\n---\n"])
def test_a_check_says_that_nothing_was_submitted(tmp_path: Path, content: str) -> None:
    result = handle_verify_md_artifact(
        _session(), FsWorkspace(tmp_path), {"artifact_type": "product_spec", "content": content}
    )

    payload = json.loads(_text(result))
    assert payload["submitted"] is False
    assert payload["repair_hint"].startswith("This was only a check: nothing was submitted")
    assert "ralph_submit_md_artifact" in payload["repair_hint"]
    assert "is staged as this artifact's draft" not in payload["repair_hint"]
    assert not list(tmp_path.rglob("*product_spec*"))


@pytest.mark.parametrize(
    ("phase", "optional", "parallel_worker", "expected"),
    [
        ("planning", False, False, "plan"),
        ("development_analysis", False, False, "development_analysis_decision"),
        ("planning", True, False, None),
        ("planning", False, True, None),
        ("a_phase_without_an_artifact", False, False, None),
    ],
)
def test_the_pipeline_names_the_required_artifact_to_the_tool_server(
    tmp_path: Path, phase: str, optional: bool, parallel_worker: bool, expected: str | None
) -> None:
    bundle = load_policy(_DEFAULT_POLICY)
    if optional:
        phases = dict(bundle.pipeline.phases)
        phases[phase] = phases[phase].model_copy(update={"artifact_required": False})
        bundle = bundle.model_copy(
            update={"pipeline": bundle.pipeline.model_copy(update={"phases": phases})}
        )
    registry = MagicMock()
    registry.get.return_value = AgentConfig(cmd="dev")
    told: list[object] = []

    def bridge_factory(**kwargs: object) -> object:
        told.append(kwargs["required_artifact_type"])
        raise McpServerError("stop here", restart_count=0, last_stage="spawn")

    execute_agent_effect(
        InvokeAgentEffect(agent_name="dev", phase=phase, prompt_file="PROMPT.md"),
        UnifiedConfig(),
        make_test_pipeline_deps(
            make_display_context(),
            bridge_factory=bridge_factory,
            registry_factory=lambda _config: registry,
            artifact_requirements_resolver=resolve_phase_required_artifact,
        ),
        WorkspaceScope(tmp_path),
        display_context=make_display_context(),
        policy_bundle=bundle,
        parallel_worker=parallel_worker,
        attempt_finalizer=None,
    )

    assert told == [expected]
