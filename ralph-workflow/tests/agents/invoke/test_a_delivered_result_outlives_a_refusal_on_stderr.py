from __future__ import annotations

import io
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import strategy_for_transport
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    CompletionCheckOptions,
    QuotaExhaustedError,
    check_process_result,
)
from ralph.config.enums import AgentTransport
from ralph.phases.required_artifacts import RequiredArtifact
from tests.fake_handle import _FakeHandle

if TYPE_CHECKING:
    from pathlib import Path

_RUN_ID = "run-1"
_REFUSAL = "RESOURCE_EXHAUSTED (code 429): quota exhausted\n"
_PLAN = RequiredArtifact(
    phase="planning",
    artifact_type="plan",
    artifact_path=".agent/artifacts/plan.md",
    markdown_path=None,
    normalizer=None,
)


class _HandleThatPrintedARefusal(_FakeHandle):
    def __init__(self, returncode: int) -> None:
        super().__init__(returncode=returncode)
        self.stderr = io.StringIO(_REFUSAL)


def _declare_complete(workspace: Path, run_id: str) -> None:
    (workspace / ".agent").mkdir()
    (workspace / f".agent/completion_seen_{run_id}.json").write_text(f'{{"run_id": "{run_id}"}}')


def _check_exit(
    workspace: Path,
    transport: AgentTransport,
    *,
    returncode: int = 0,
    required_artifact: RequiredArtifact | None = None,
) -> None:
    check_process_result(
        _HandleThatPrintedARefusal(returncode),
        str(transport),
        ["working"],
        CompletionCheckOptions(
            execution_strategy=strategy_for_transport(transport),
            workspace_path=workspace,
            policy=TimeoutPolicy(idle_timeout_seconds=None, parent_exit_grace_seconds=0.0),
            completion_run_id=_RUN_ID,
            required_artifact=required_artifact,
        ),
    )


@pytest.mark.parametrize("returncode", [0, 1])
@pytest.mark.parametrize("transport", list(AgentTransport))
def test_a_delivered_result_counts_whatever_stderr_says(
    tmp_path: Path, transport: AgentTransport, returncode: int
) -> None:
    _declare_complete(tmp_path, _RUN_ID)

    _check_exit(tmp_path, transport, returncode=returncode)


@pytest.mark.parametrize("returncode", [0, 1])
@pytest.mark.parametrize("transport", list(AgentTransport))
def test_a_refusal_without_a_result_is_still_a_used_up_quota(
    tmp_path: Path, transport: AgentTransport, returncode: int
) -> None:
    with pytest.raises(QuotaExhaustedError):
        _check_exit(tmp_path, transport, returncode=returncode)


def test_a_result_of_another_run_does_not_hide_the_refusal(tmp_path: Path) -> None:
    _declare_complete(tmp_path, "some-other-run")

    with pytest.raises(QuotaExhaustedError):
        _check_exit(tmp_path, AgentTransport.CODEX)


def test_a_declared_result_without_its_artifact_does_not_hide_the_refusal(tmp_path: Path) -> None:
    _declare_complete(tmp_path, _RUN_ID)

    with pytest.raises(QuotaExhaustedError):
        _check_exit(tmp_path, AgentTransport.CODEX, required_artifact=_PLAN)
