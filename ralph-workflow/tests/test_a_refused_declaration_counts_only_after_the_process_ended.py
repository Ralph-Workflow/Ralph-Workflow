from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.completion_signals import completion_signals_terminal, evaluate_completion
from ralph.agents.execution_state import ClaudeExecutionStrategy, OpenCodeExecutionStrategy
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    AgentInvocationError,
    CompletionCheckOptions,
    InvokeOptions,
    check_process_result,
    invoke_agent,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.mcp.artifacts.completion_receipts import clear_refused_declaration
from ralph.mcp.protocol.env import MCP_RUN_ID_ENV
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.coordination import handle_declare_complete
from ralph.mcp.tools.md_artifact import handle_submit_md_artifact
from ralph.phases.required_artifacts import RequiredArtifact
from ralph.pipeline.phase_agent_handler import compute_graded_phase_verdict
from ralph.workspace.fs import FsWorkspace
from tests.fake_handle import _FakeHandle

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from ralph.agents.execution_state import BaseExecutionStrategy

_RUN_ID = "run-1"
_ARTIFACT = RequiredArtifact(
    phase="planning",
    artifact_type="product_spec",
    artifact_path=".agent/artifacts/product_spec.md",
    markdown_path=None,
    normalizer=None,
)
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
- [C1] Delivered before the end
"""


def _session(broker_secret: str | None = None) -> AgentSession:
    return AgentSession(
        session_id="planning-1",
        run_id=_RUN_ID,
        drain="planning",
        capabilities={"artifact.submit", "artifact.plan_read", "artifact.plan_write"},
        required_artifact_type="product_spec",
        broker_secret=broker_secret,
    )


def _write_the_fallback_file(_session: AgentSession, root: Path) -> None:
    fallback = root / ".agent" / "tmp" / "product_spec.md"
    fallback.parent.mkdir(parents=True, exist_ok=True)
    fallback.write_text(_SPEC, encoding="utf-8")


def _submit(session: AgentSession, root: Path) -> None:
    submitted = handle_submit_md_artifact(
        session, FsWorkspace(root), {"artifact_type": "product_spec", "content": _SPEC}
    )
    assert not submitted.is_error


def _is_refused(session: AgentSession, root: Path, times: int = 1) -> None:
    for _ in range(times):
        answer = handle_declare_complete(session, FsWorkspace(root), {"summary": "Done"})
        assert "Task declared complete" not in str(answer.content)


def _stops_a_live_agent(root: Path) -> bool:
    return completion_signals_terminal(
        evaluate_completion(root, required_artifact=_ARTIFACT, run_id=_RUN_ID)
    )


def _end_the_process(
    root: Path, strategy: BaseExecutionStrategy, secret: str | None = None
) -> None:
    check_process_result(
        _FakeHandle(returncode=0),
        "opencode",
        ["work"],
        CompletionCheckOptions(
            execution_strategy=strategy,
            workspace_path=root,
            required_artifact=_ARTIFACT,
            completion_run_id=_RUN_ID,
            sentinel_secret=secret,
            receipt_secret=secret,
            policy=TimeoutPolicy(idle_timeout_seconds=None),
        ),
        _clock=FakeClock(),
    )


_DELIVERIES = [_write_the_fallback_file, _submit]


@pytest.mark.parametrize("strategy", [OpenCodeExecutionStrategy, ClaudeExecutionStrategy])
@pytest.mark.parametrize("deliver", _DELIVERIES)
def test_an_agent_that_delivers_after_a_refusal_and_ends_has_completed(
    tmp_path: Path,
    deliver: Callable[[AgentSession, Path], None],
    strategy: Callable[[], BaseExecutionStrategy],
) -> None:
    session = _session()
    _is_refused(session, tmp_path)
    deliver(session, tmp_path)

    _end_the_process(tmp_path, strategy())


def test_a_refused_declaration_counts_only_with_the_signature_of_this_run(tmp_path: Path) -> None:
    signed, forged = tmp_path / "signed", tmp_path / "forged"
    for root, secret in ((signed, "secret"), (forged, "another")):
        _is_refused(_session(secret), root)
        _submit(_session("secret"), root)

    _end_the_process(signed, OpenCodeExecutionStrategy(), "secret")
    with pytest.raises(AgentInvocationError):
        _end_the_process(forged, OpenCodeExecutionStrategy(), "secret")


def test_a_first_attempt_has_no_note_to_clear_and_creates_nothing(tmp_path: Path) -> None:
    clear_refused_declaration(tmp_path, _RUN_ID)

    assert list(tmp_path.iterdir()) == []


def test_the_verdict_after_the_process_ended_is_that_of_an_accepted_declaration(
    tmp_path: Path,
) -> None:
    refused, accepted, undeclared = (tmp_path / name for name in ("refused", "accepted", "none"))
    _is_refused(_session(), refused)
    for root in (refused, accepted, undeclared):
        _submit(_session(), root)
    assert not handle_declare_complete(_session(), FsWorkspace(accepted), {}).is_error

    verdicts = [
        compute_graded_phase_verdict(root, _ARTIFACT, _RUN_ID)
        for root in (refused, accepted, undeclared)
    ]

    assert verdicts[0] == verdicts[1]
    assert verdicts[0] != verdicts[2]


@pytest.mark.parametrize("refusals", [1, 4])
@pytest.mark.parametrize("deliver", _DELIVERIES)
def test_a_live_agent_is_not_stopped_when_it_delivers_after_a_refusal(
    tmp_path: Path, deliver: Callable[[AgentSession, Path], None], refusals: int
) -> None:
    session = _session()
    _is_refused(session, tmp_path, refusals)
    deliver(session, tmp_path)

    assert not _stops_a_live_agent(tmp_path)

    _end_the_process(tmp_path, OpenCodeExecutionStrategy())


def test_a_refused_agent_that_delivers_nothing_has_not_completed(tmp_path: Path) -> None:
    _is_refused(_session(), tmp_path, 4)

    with pytest.raises(AgentInvocationError):
        _end_the_process(tmp_path, OpenCodeExecutionStrategy())


def test_an_agent_that_never_declared_has_not_completed(tmp_path: Path) -> None:
    _submit(_session(), tmp_path)

    with pytest.raises(AgentInvocationError):
        _end_the_process(tmp_path, OpenCodeExecutionStrategy())


def test_a_refused_declaration_of_the_previous_attempt_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def next_attempt(*_args: object, **_kwargs: object) -> Iterator[str]:
        _submit(_session(), tmp_path)
        yield "work\n"
        _end_the_process(tmp_path, OpenCodeExecutionStrategy())

    monkeypatch.setattr("ralph.agents.invoke.run_subprocess_and_read_lines", next_attempt)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Go on", encoding="utf-8")
    _is_refused(_session(), tmp_path)

    with pytest.raises(AgentInvocationError):
        list(
            invoke_agent(
                AgentConfig(cmd="pi", transport=AgentTransport.GENERIC),
                str(prompt),
                options=InvokeOptions(
                    show_progress=False,
                    workspace_path=tmp_path,
                    extra_env={str(MCP_RUN_ID_ENV): _RUN_ID},
                ),
                _clock=FakeClock(),
            )
        )
