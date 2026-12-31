from __future__ import annotations

import json
from pathlib import Path

import pytest

from ralph.display.activity_event_kind import ActivityEventKind
from ralph.display.activity_model import make_event
from ralph.display.activity_provider import ActivityProvider
from ralph.display.agent_event_renderer import render_event
from ralph.display.event_options import EventOptions
from ralph.mcp.tools._exec_job_tools import (
    EXEC_CANCEL_TOOL,
    EXEC_WAIT_TOOL,
    handle_exec_cancel,
    handle_exec_wait,
)
from ralph.mcp.tools._exec_jobs import (
    ExecJobError,
    ExecJobRegistry,
    JobResult,
    JobSnapshot,
)
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_ENV
from ralph.mcp.tools.coordination import (
    CapabilityDeniedError,
    InvalidParamsError,
    ToolContent,
)
from ralph.process.manager._liveness_assessor import LivenessVerdict
from ralph.timeout_defaults import EXEC_SOFT_REPLY_BUDGET_MS
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot
from tests.test_exec_jobs import _TestEnv

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_running_job_states_how_long_it_may_run_unpolled": (
        "a job with a declared max_runtime_ms may now stay idle and unpolled for 900 s instead of "
        "120 s, so the expected idle limit depends on the declared limit, and its stall window "
        "runs only while nobody polls it; the text now says that the limit holds whether or not the job is polled, because the old wording suggested that polling avoids it"
    ),
}


class _MockExecJobRegistry(ExecJobRegistry):
    def __init__(
        self,
        *,
        wait_outcome: JobSnapshot | JobResult | Exception | None = None,
        cancel_outcome: JobResult | Exception | None = None,
        job_capabilities: dict[str, str] | None = None,
    ) -> None:
        self._wait_outcome = wait_outcome
        self._cancel_outcome = cancel_outcome
        self.waited_calls: list[dict[str, object]] = []
        self.cancelled_calls: list[dict[str, object]] = []
        self._job_capabilities = job_capabilities or {}

    def wait(
        self,
        job_id: str,
        *,
        wait_ms: int,
        capability: str,
        progress: object = None,
    ) -> JobSnapshot | JobResult:
        del progress
        self.waited_calls.append({"job_id": job_id, "wait_ms": wait_ms, "capability": capability})
        expected_cap = self._job_capabilities.get(job_id)
        if expected_cap is not None and expected_cap != capability:
            raise ExecJobError(
                job_id,
                f"capability mismatch: expected {expected_cap}, got {capability}",
            )
        if isinstance(self._wait_outcome, Exception):
            raise self._wait_outcome
        if self._wait_outcome is not None:
            return self._wait_outcome
        raise ExecJobError(
            job_id,
            "unknown or expired job; process was killed or lost in server restart",
        )

    def cancel(self, job_id: str, *, capability: str) -> JobResult:
        self.cancelled_calls.append({"job_id": job_id, "capability": capability})
        expected_cap = self._job_capabilities.get(job_id)
        if expected_cap is not None and expected_cap != capability:
            raise ExecJobError(
                job_id,
                f"capability mismatch: expected {expected_cap}, got {capability}",
            )
        if isinstance(self._cancel_outcome, Exception):
            raise self._cancel_outcome
        if self._cancel_outcome is not None:
            return self._cancel_outcome
        raise ExecJobError(
            job_id,
            "unknown or expired job; process was killed or lost in server restart",
        )


class TestExecWaitAndCancelHandlers:
    def test_exec_wait_snapshot_when_still_running(self, tmp_path: Path) -> None:
        verdict = LivenessVerdict(
            score=0.2,
            pressure=0.1,
            stall_window_s=60.0,
            strongest_rule="",
            suspicious=False,
            verdict_kind="working",
            signals={"OutputRecent": 0.5},
            elapsed_s=12.5,
        )
        snapshot = JobSnapshot(
            job_id="job_active_123",
            running=True,
            elapsed_s=12.5,
            output={"stdout": "working...", "preview": "working..."},
            verdict=verdict,
            instruction="call exec_wait; do not re-run",
        )
        reg = _MockExecJobRegistry(wait_outcome=snapshot)
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        result = handle_exec_wait(
            session,
            workspace,
            {"job_id": "job_active_123", "wait_ms": 30000},
            registry=reg,
        )

        assert result.is_error is False
        assert len(result.content) == 1
        content = result.content[0]
        assert isinstance(content, ToolContent)
        data = json.loads(content.text)
        assert isinstance(data, dict)
        assert data["job_id"] == "job_active_123"
        assert data["running"] is True
        shown = make_event(
            provider=ActivityProvider.UNKNOWN,
            kind=ActivityEventKind.TOOL_RESULT,
            options=EventOptions(content=content.text, metadata={"tool": "exec_wait"}),
        )
        assert "still running after 12 s (job_active_123)" in render_event(shown).plain
        assert data["instruction"] == "call exec_wait; do not re-run"
        assert data["elapsed_s"] == 12.5
        verdict_data = data["verdict"]
        assert isinstance(verdict_data, dict)
        assert verdict_data["score"] == 0.2
        assert verdict_data["verdict_kind"] == "working"
        assert reg.waited_calls == [
            {"job_id": "job_active_123", "wait_ms": 30000, "capability": "ProcessExecBounded"}
        ]

    def test_exec_wait_final_result_success(self, tmp_path: Path) -> None:
        final_result = JobResult(
            job_id="job_done_456",
            returncode=0,
            output={"stdout": "success output", "preview": "success output"},
            kill_cause=None,
            verdict=None,
            elapsed_s=5.0,
            cancelled=False,
        )
        reg = _MockExecJobRegistry(wait_outcome=final_result)
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        result = handle_exec_wait(
            session,
            workspace,
            {"job_id": "job_done_456"},
            registry=reg,
        )

        assert result.is_error is False
        content = result.content[0]
        assert isinstance(content, ToolContent)
        data = json.loads(content.text)
        assert isinstance(data, dict)
        assert data["job_id"] == "job_done_456"
        assert data["returncode"] == 0
        assert data["running"] is False

    def test_exec_wait_final_result_nonzero_exit_is_error(self, tmp_path: Path) -> None:
        final_result = JobResult(
            job_id="job_failed_789",
            returncode=2,
            output={"stdout": "", "stderr": "command failed"},
            kill_cause=None,
            verdict=None,
            elapsed_s=3.0,
            cancelled=False,
        )
        reg = _MockExecJobRegistry(wait_outcome=final_result)
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        result = handle_exec_wait(
            session,
            workspace,
            {"job_id": "job_failed_789"},
            registry=reg,
        )

        assert result.is_error is True
        content = result.content[0]
        assert isinstance(content, ToolContent)
        data = json.loads(content.text)
        assert isinstance(data, dict)
        assert data["returncode"] == 2

    def test_exec_wait_kill_cause_stalled_renders_error(self, tmp_path: Path) -> None:
        killed_result = JobResult(
            job_id="job_stalled_101",
            returncode=None,
            output={"stdout": ""},
            kill_cause="stalled",
            verdict=None,
            elapsed_s=60.0,
        )
        reg = _MockExecJobRegistry(wait_outcome=killed_result)
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        result = handle_exec_wait(
            session,
            workspace,
            {"job_id": "job_stalled_101"},
            registry=reg,
        )

        assert result.is_error is True
        content = result.content[0]
        assert isinstance(content, ToolContent)
        text = content.text.lower()
        assert "stall" in text or "terminated: stalled" in text
        assert "run it in the background" not in text

    def test_exec_wait_kill_cause_hard_cap_renders_error(self, tmp_path: Path) -> None:
        killed_result = JobResult(
            job_id="job_hard_cap_102",
            returncode=None,
            output={"stdout": ""},
            kill_cause="hard_cap",
            verdict=None,
            elapsed_s=3600.0,
        )
        reg = _MockExecJobRegistry(wait_outcome=killed_result)
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        result = handle_exec_wait(
            session,
            workspace,
            {"job_id": "job_hard_cap_102"},
            registry=reg,
        )

        assert result.is_error is True
        content = result.content[0]
        assert isinstance(content, ToolContent)
        text = content.text.lower()
        assert "ceiling" in text
        assert "run it in the background" not in text

    def test_exec_wait_unknown_or_expired_job_id_returns_is_error(self, tmp_path: Path) -> None:
        reg = _MockExecJobRegistry(
            wait_outcome=ExecJobError(
                "job_nonexistent",
                "unknown or expired job; process was killed or lost in server restart",
            )
        )
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        result = handle_exec_wait(
            session,
            workspace,
            {"job_id": "job_nonexistent"},
            registry=reg,
        )

        assert result.is_error is True
        content = result.content[0]
        assert isinstance(content, ToolContent)
        assert "unknown or expired job" in content.text

    def test_exec_wait_capability_mismatch_returns_is_error(self, tmp_path: Path) -> None:
        reg = _MockExecJobRegistry(job_capabilities={"job_unbounded": "ProcessExecUnbounded"})
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        result = handle_exec_wait(
            session,
            workspace,
            {"job_id": "job_unbounded"},
            registry=reg,
        )

        assert result.is_error is True
        content = result.content[0]
        assert isinstance(content, ToolContent)
        assert "capability mismatch" in content.text

    def test_exec_wait_no_capability_raises_capability_denied(self, tmp_path: Path) -> None:
        session = MockSession(set())
        workspace = MockWorkspaceRoot(tmp_path)

        with pytest.raises(CapabilityDeniedError):
            handle_exec_wait(session, workspace, {"job_id": "job_123"})

    def test_exec_wait_invalid_params_empty_job_id(self, tmp_path: Path) -> None:
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        with pytest.raises(InvalidParamsError, match="'job_id'"):
            handle_exec_wait(session, workspace, {"job_id": ""})

    def test_exec_wait_clamps_wait_ms_to_soft_reply_budget(self, tmp_path: Path) -> None:
        snapshot = JobSnapshot(
            job_id="job_123",
            running=True,
            elapsed_s=1.0,
            output={},
            verdict=None,
            instruction="call exec_wait; do not re-run",
        )
        reg = _MockExecJobRegistry(wait_outcome=snapshot)
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        handle_exec_wait(
            session,
            workspace,
            {"job_id": "job_123", "wait_ms": 999_999},
            registry=reg,
        )

        assert reg.waited_calls[0]["wait_ms"] == EXEC_SOFT_REPLY_BUDGET_MS

    def test_exec_cancel_running_job_succeeds(self, tmp_path: Path) -> None:
        cancel_result = JobResult(
            job_id="job_running_to_cancel",
            returncode=None,
            output={"stdout": "partial before cancel"},
            kill_cause=None,
            verdict=None,
            elapsed_s=15.0,
            cancelled=True,
        )
        reg = _MockExecJobRegistry(cancel_outcome=cancel_result)
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        result = handle_exec_cancel(
            session,
            workspace,
            {"job_id": "job_running_to_cancel"},
            registry=reg,
        )

        assert result.is_error is False
        content = result.content[0]
        assert isinstance(content, ToolContent)
        data = json.loads(content.text)
        assert isinstance(data, dict)
        assert data["job_id"] == "job_running_to_cancel"
        assert data["cancelled"] is True
        assert data["elapsed_s"] == 15.0
        assert reg.cancelled_calls == [
            {"job_id": "job_running_to_cancel", "capability": "ProcessExecBounded"}
        ]

    def test_exec_cancel_unknown_job_id_returns_is_error(self, tmp_path: Path) -> None:
        reg = _MockExecJobRegistry(
            cancel_outcome=ExecJobError("job_lost", "unknown or expired job")
        )
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        result = handle_exec_cancel(
            session,
            workspace,
            {"job_id": "job_lost"},
            registry=reg,
        )

        assert result.is_error is True
        content = result.content[0]
        assert isinstance(content, ToolContent)
        assert "unknown or expired job" in content.text

    def test_exec_cancel_capability_mismatch_returns_is_error(self, tmp_path: Path) -> None:
        reg = _MockExecJobRegistry(job_capabilities={"job_unbounded": "ProcessExecUnbounded"})
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        result = handle_exec_cancel(
            session,
            workspace,
            {"job_id": "job_unbounded"},
            registry=reg,
        )

        assert result.is_error is True
        content = result.content[0]
        assert isinstance(content, ToolContent)
        assert "capability mismatch" in content.text

    def test_exec_cancel_no_capability_raises_capability_denied(self, tmp_path: Path) -> None:
        session = MockSession(set())
        workspace = MockWorkspaceRoot(tmp_path)

        with pytest.raises(CapabilityDeniedError):
            handle_exec_cancel(session, workspace, {"job_id": "job_123"})

    def test_exec_cancel_invalid_params_missing_job_id(self, tmp_path: Path) -> None:
        session = MockSession({"ProcessExecBounded"})
        workspace = MockWorkspaceRoot(tmp_path)

        with pytest.raises(InvalidParamsError, match="'job_id'"):
            handle_exec_cancel(session, workspace, {})


def test_tool_constants() -> None:
    assert EXEC_WAIT_TOOL == "exec_wait"
    assert EXEC_CANCEL_TOOL == "exec_cancel"


def test_exec_wait_for_restart_lost_job_id_returns_idempotent_nonretryable_error(
    tmp_path: Path,
) -> None:
    reg = _MockExecJobRegistry(
        wait_outcome=ExecJobError(
            "job_old_server_id",
            "unknown or expired job; process was killed or lost in server restart",
        )
    )
    session = MockSession({"ProcessExecBounded"})
    workspace = MockWorkspaceRoot(tmp_path)

    result = handle_exec_wait(
        session,
        workspace,
        {"job_id": "job_old_server_id", "wait_ms": 5000},
        registry=reg,
    )
    assert result.is_error is True
    content = result.content[0]
    assert isinstance(content, ToolContent)
    text = content.text
    assert "lost in server restart" in text, text
    assert "unknown or expired job" in text
    with pytest.raises(ValueError):
        json.loads(text)
    assert reg.waited_calls[-1]["job_id"] == "job_old_server_id"

    result2 = handle_exec_wait(
        session,
        workspace,
        {"job_id": "job_old_server_id", "wait_ms": 0},
        registry=reg,
    )
    assert result2.is_error is True
    content2 = result2.content[0]
    assert isinstance(content2, ToolContent)
    text2 = content2.text
    assert "lost in server restart" in text2
    with pytest.raises(ValueError):
        json.loads(text2)

    assert [c["job_id"] for c in reg.waited_calls] == [
        "job_old_server_id",
        "job_old_server_id",
    ]


def test_exec_wait_on_an_already_delivered_job_returns_a_short_final_answer(
    tmp_path: Path,
) -> None:
    long_stdout = "line of build output\n" * 2000 + "all tests passed\n"
    redelivered = JobResult(
        job_id="job_done_twice",
        returncode=0,
        output={"stdout": long_stdout, "stderr": "", "preview": long_stdout},
        kill_cause=None,
        verdict=None,
        elapsed_s=42.0,
        cancelled=False,
        redelivered=True,
    )
    reg = _MockExecJobRegistry(wait_outcome=redelivered)

    result = handle_exec_wait(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"job_id": "job_done_twice"},
        registry=reg,
    )

    assert result.is_error is False
    content = result.content[0]
    assert isinstance(content, ToolContent)
    assert len(content.text) < 2048
    data = json.loads(content.text)
    assert isinstance(data, dict)
    assert data["running"] is False
    assert data["returncode"] == 0
    assert str(data["output_tail"]).endswith("all tests passed\n")
    assert "do not call exec_wait" in str(data["instruction"]).lower()


@pytest.mark.parametrize(
    ("declared", "limit", "idle_limit", "stall_limit"),
    [
        (
            900_000,
            "stopped at its limit of 900 s, even if it is still working and you call exec_wait",
            "900 s",
            "once you stop polling for 120 s",
        ),
        (
            None,
            "If no exec_wait call arrives at all, it is stopped after 900 s, because it has no max_runtime_ms",
            "120 s",
            "even while you poll",
        ),
    ],
)
def test_a_running_job_states_how_long_it_may_run_unpolled(
    tmp_path: Path, declared: int | None, limit: str, idle_limit: str, stall_limit: str
) -> None:
    env = _TestEnv()
    job_id = env.registry.start(["work"], max_runtime_ms=declared, capability="ProcessExecBounded")

    waited = handle_exec_wait(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"job_id": job_id, "wait_ms": 1},
        registry=env.registry,
    )

    content = waited.content[0]
    assert isinstance(content, ToolContent)
    stated = json.loads(content.text)["unpolled_limit"]
    assert limit in stated
    assert f"shows no work and no exec_wait call arrives for {idle_limit}" in stated
    assert "Waiting for a lock or a slot counts as no work" in stated
    assert f"its timeout_ms of 90 s limits that {stall_limit}" in stated


@pytest.mark.parametrize(("declared", "told"), [(None, True), (900_000, False)])
def test_a_running_job_without_a_declared_limit_states_that_polling_does_not_save_it(
    declared: int | None, told: bool
) -> None:
    env = _TestEnv()
    job_id = env.registry.start(["work"], max_runtime_ms=declared, capability="ProcessExecBounded")

    snapshot = env.registry.wait(job_id, wait_ms=0, capability="ProcessExecBounded")

    assert isinstance(snapshot, JobSnapshot)
    sentence = "Even while you poll it, it is stopped after 900 s without output, file activity"
    assert (sentence in snapshot.unpolled_limit) is told


def test_a_running_job_names_exec_wait_as_the_client_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, "mcp__ralph__")
    env = _TestEnv()
    job_id = env.registry.start(["work"], capability="ProcessExecBounded")

    waited = handle_exec_wait(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"job_id": job_id, "wait_ms": 1},
        registry=env.registry,
    )

    content = waited.content[0]
    assert isinstance(content, ToolContent)
    payload = json.loads(content.text)
    assert "call mcp__ralph__exec_wait" in payload["instruction"]
    stated = payload["unpolled_limit"]
    assert stated.count("mcp__ralph__exec_wait") == stated.count("exec_wait") > 0
