from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import strategy_for_transport
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    CompletionCheckOptions,
    PiProviderFailureExitError,
    check_process_result,
)
from ralph.config.enums import AgentTransport
from ralph.phases.required_artifacts import RequiredArtifact
from tests.fake_handle import _FakeHandle

if TYPE_CHECKING:
    from pathlib import Path

_DROPPED = "terminated: other side closed (UND_ERR_SOCKET)"
_OVERLOADED = "server cluster is currently under high load (529)"


def _assistant(stop_reason: str, error: str | None = None) -> dict[str, object]:
    message: dict[str, object] = {"role": "assistant", "stopReason": stop_reason}
    if error is not None:
        message["errorMessage"] = error
    return message


def _turn(stop_reason: str, error: str | None = None) -> list[str]:
    message = _assistant(stop_reason, error)
    return [
        json.dumps({"type": "message_end", "message": message}),
        json.dumps({"type": "turn_end", "message": message}),
    ]


def _agent_end(*messages: dict[str, object]) -> str:
    return json.dumps({"type": "agent_end", "messages": list(messages)})


def _provider_failure_blamed_for(output: list[str], workspace: Path) -> str | None:
    options = CompletionCheckOptions(
        execution_strategy=strategy_for_transport(AgentTransport.PI),
        workspace_path=workspace,
        required_artifact=RequiredArtifact(
            phase="development",
            artifact_type="development_result",
            artifact_path=".agent/artifacts/development_result.md",
            markdown_path=None,
            normalizer=None,
        ),
        policy=TimeoutPolicy(idle_timeout_seconds=None, parent_exit_grace_seconds=0.0),
    )
    try:
        check_process_result(_FakeHandle(returncode=0), "pi/minimax/MiniMax-M3", output, options)
    except PiProviderFailureExitError as failure:
        return failure.stderr
    return None


@pytest.mark.parametrize("stop_reason", ("stop", "toolUse"))
def test_a_turn_that_completed_after_the_failure_clears_it(
    stop_reason: str, tmp_path: Path
) -> None:
    output = [*_turn("error", _DROPPED), *_turn(stop_reason)]

    assert _provider_failure_blamed_for(output, tmp_path) is None


def test_a_history_whose_last_turn_completed_does_not_report_an_older_failure(
    tmp_path: Path,
) -> None:
    output = [_agent_end(_assistant("error", _DROPPED), _assistant("stop"))]

    assert _provider_failure_blamed_for(output, tmp_path) is None


def test_a_tool_result_after_the_failure_does_not_clear_it(tmp_path: Path) -> None:
    tool_result = {"type": "message_end", "message": {"role": "toolResult"}}
    output = [*_turn("error", _DROPPED), json.dumps(tool_result)]

    assert _DROPPED in (_provider_failure_blamed_for(output, tmp_path) or "")


def test_a_failure_after_recovered_work_is_the_one_reported(tmp_path: Path) -> None:
    output = [*_turn("error", _DROPPED), *_turn("toolUse"), *_turn("error", _OVERLOADED)]

    assert _OVERLOADED in (_provider_failure_blamed_for(output, tmp_path) or "")


def test_a_started_but_unfinished_turn_does_not_clear_the_failure(tmp_path: Path) -> None:
    started = {"type": "message_start", "message": _assistant("pending")}
    output = [*_turn("error", _DROPPED), json.dumps(started)]

    assert _DROPPED in (_provider_failure_blamed_for(output, tmp_path) or "")
