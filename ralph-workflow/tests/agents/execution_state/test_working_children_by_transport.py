from __future__ import annotations

import json
import os
import time
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import AgentExecutionState, strategy_for_transport
from ralph.agents.execution_state.agy_worker_runs import AgyWorkerRuns
from ralph.agents.execution_state.codex_children import CodexChildren
from ralph.agents.execution_state.working_children import WorkingChildren
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WatchdogFireReason,
    WatchdogVerdict,
)
from ralph.agents.invoke import (
    IdleStreamTimeoutError,
    ProcessLineReader,
    ProcessReaderCtx,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.process.child_liveness import ChildLivenessRegistry
from ralph.timeout_defaults import IDLE_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.agents.execution_state import BaseExecutionStrategy


def _registry() -> ChildLivenessRegistry:
    return ChildLivenessRegistry(
        progress_ttl=45.0, heartbeat_ttl=15.0, stale_label_ttl=10.0, exit_reconcile=5.0
    )


def _strategy(transport: AgentTransport) -> BaseExecutionStrategy:
    return strategy_for_transport(transport, registry=_registry())


def _agy_dispatch(transcript: Path) -> str:
    return json.dumps(
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": "lead",
                "step_index": 7,
                "state": "DONE",
                "step_type": "subagent",
                "tool_name": "invoke_subagent",
                "subagent_info": {
                    "subagents": [
                        {
                            "type_name": "research",
                            "conversation_id": "child",
                            "log_uri": transcript.as_uri(),
                        }
                    ]
                },
            },
        }
    )


_AGY_CALLS_A_TOOL = {
    "type": "PLANNER_RESPONSE",
    "status": "DONE",
    "tool_calls": [{"name": "read_file", "args": {}}],
}
_AGY_FINAL_ANSWER = {"type": "PLANNER_RESPONSE", "status": "DONE", "content": "Findings"}


def _codex_item(event: str, **item: object) -> str:
    return json.dumps({"type": event, "item": {"id": "item_1", **item}})


def _codex_spawn(thread_id: str) -> str:
    return _codex_item(
        "item.completed",
        type="collab_tool_call",
        tool="spawn_agent",
        receiver_thread_ids=[thread_id],
        agents_states={},
        status="completed",
    )


_CODEX_CHILD_ENDED = _codex_item("item.completed", type="sub_agent_activity", kind="completed")


def _claude_child_line(parent: str) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "parent_tool_use_id": parent,
            "message": {"content": [{"type": "text", "text": "reading"}]},
        }
    )


def _claude_child_result(parent: str) -> str:
    return json.dumps(
        {
            "type": "user",
            "parent_tool_use_id": None,
            "message": {"content": [{"type": "tool_result", "tool_use_id": parent}]},
        }
    )


def _opencode_task_ended(session_id: str) -> str:
    return json.dumps(
        {
            "type": "tool_use",
            "part": {
                "type": "tool",
                "tool": "task",
                "callID": "call-1",
                "state": {"status": "completed", "metadata": {"sessionId": session_id}},
            },
        }
    )


def _start_child(transport: AgentTransport, strategy: BaseExecutionStrategy, tmp: Path) -> None:
    if transport is AgentTransport.AGY:
        (tmp / "transcript.jsonl").write_text(json.dumps(_AGY_CALLS_A_TOOL) + "\n")
        strategy.observe_line(_agy_dispatch(tmp / "transcript.jsonl"))
    elif transport is AgentTransport.CODEX:
        strategy.observe_line(_codex_spawn("thread-1"))
    elif transport is AgentTransport.CLAUDE:
        strategy.observe_line(_claude_child_line("toolu_1"))
    elif transport is AgentTransport.PI:
        _write_pi_status(tmp, "running")
        strategy.observe_line(
            json.dumps(
                {"type": "tool_execution_end", "result": {"details": {"asyncDir": str(tmp)}}}
            )
        )
    else:
        strategy.record_native_child_progress("ses_child")


def _write_pi_status(run_dir: Path, state: str) -> None:
    status = {"state": state, "lastActivityAt": time.time() * 1000}
    (run_dir / "status.json").write_text(json.dumps(status))


def _end_child(transport: AgentTransport, strategy: BaseExecutionStrategy, tmp: Path) -> None:
    if transport is AgentTransport.AGY:
        with (tmp / "transcript.jsonl").open("a") as transcript:
            transcript.write(json.dumps(_AGY_FINAL_ANSWER) + "\n")
    elif transport is AgentTransport.CODEX:
        strategy.observe_line(_CODEX_CHILD_ENDED)
    elif transport is AgentTransport.CLAUDE:
        strategy.observe_line(_claude_child_result("toolu_1"))
    elif transport is AgentTransport.PI:
        _write_pi_status(tmp, "complete")
    else:
        strategy.observe_line(_opencode_task_ended("ses_child"))


def _verdict_after_five_identical_calls(
    strategy: BaseExecutionStrategy,
) -> tuple[WatchdogVerdict, WatchdogFireReason | None]:
    clock = FakeClock()
    watchdog = IdleWatchdog(
        TimeoutPolicy(
            idle_timeout_seconds=300.0,
            repeated_error_consecutive_threshold=5,
            activity_evidence_ttl_seconds=30.0,
        ),
        clock,
        corroborator=lambda: CorroborationSnapshot(
            children_working=strategy.children_are_working()
        ),
    )
    for index in range(5):
        watchdog.record_tool_call_activity("status", {"action": "list"}, call_id=f"call_{index}")
        clock.advance(1.0)
    verdict = watchdog.evaluate(classify_quiet=lambda: AgentExecutionState.ACTIVE)
    return verdict, watchdog.last_fire_reason


_TRANSPORTS_WITH_CHILDREN = [
    AgentTransport.AGY,
    AgentTransport.CODEX,
    AgentTransport.CLAUDE,
    AgentTransport.CLAUDE_INTERACTIVE,
    AgentTransport.OPENCODE,
    AgentTransport.PI,
]


def test_only_agy_children_that_still_work_are_counted(tmp_path: Path) -> None:
    strategy = _strategy(AgentTransport.AGY)
    assert strategy.working_child_count() == 0
    for name, last_entry in {
        "a": _AGY_CALLS_A_TOOL,
        "b": _AGY_CALLS_A_TOOL,
        "done": _AGY_FINAL_ANSWER,
    }.items():
        (tmp_path / name).write_text(json.dumps(last_entry) + "\n")
        strategy.observe_line(_agy_dispatch(tmp_path / name))

    assert strategy.working_child_count() == 2


@pytest.mark.parametrize("transport", _TRANSPORTS_WITH_CHILDREN)
def test_a_lead_that_polls_while_its_child_works_is_not_stopped(
    transport: AgentTransport, tmp_path: Path
) -> None:
    strategy = _strategy(transport)
    _start_child(transport, strategy, tmp_path)

    assert _verdict_after_five_identical_calls(strategy)[0] is WatchdogVerdict.CONTINUE


@pytest.mark.parametrize("transport", _TRANSPORTS_WITH_CHILDREN)
def test_a_lead_without_children_that_repeats_itself_is_stopped(transport: AgentTransport) -> None:
    assert _verdict_after_five_identical_calls(_strategy(transport)) == (
        WatchdogVerdict.FIRE,
        WatchdogFireReason.REPEATED_IDENTICAL_TOOL_CALL,
    )


@pytest.mark.parametrize(
    "transport",
    [t for t in _TRANSPORTS_WITH_CHILDREN if t is not AgentTransport.CLAUDE_INTERACTIVE],
)
def test_a_lead_that_repeats_itself_after_its_child_ended_is_stopped(
    transport: AgentTransport, tmp_path: Path
) -> None:
    strategy = _strategy(transport)
    _start_child(transport, strategy, tmp_path)
    _end_child(transport, strategy, tmp_path)

    assert _verdict_after_five_identical_calls(strategy)[0] is WatchdogVerdict.FIRE


_POLL_LINES: dict[AgentTransport, dict[str, object]] = {
    AgentTransport.AGY: {
        "event": "step_update",
        "step_update": {
            "state": "ACTIVE",
            "step_type": "tool",
            "tool_name": "manage_subagents",
            "tool_info": {"name": "manage_subagents", "parameters": {"action": "status"}},
        },
    },
    AgentTransport.CODEX: {
        "type": "item.started",
        "item": {"type": "command_execution", "command": "sleep 30"},
    },
    AgentTransport.CLAUDE: {
        "type": "assistant",
        "parent_tool_use_id": None,
        "message": {
            "content": [{"type": "tool_use", "name": "TaskOutput", "input": {"task_id": "a"}}]
        },
    },
    AgentTransport.PI: {
        "type": "tool_execution_start",
        "toolName": "subagent",
        "args": {"action": "status"},
    },
    AgentTransport.OPENCODE: {
        "type": "tool_use",
        "part": {
            "type": "tool",
            "tool": "task_status",
            "state": {"status": "completed", "input": {"task_id": "ses_child"}},
        },
    },
}


class _EndedProcess:
    stdin = None
    pid: int | None = None

    def __init__(self, lines: list[str]) -> None:
        self.stdout = iter(lines)

    def poll(self) -> int | None:
        return 0

    def terminate(self, *, grace_period_s: float = 0.5, **_kwargs: object) -> None:
        del grace_period_s

    def descendant_snapshot(self) -> tuple[int, float | None]:
        return (0, None)


def _child_seen_by_the_reader(transport: AgentTransport, transcript: Path) -> str:
    if transport is AgentTransport.AGY:
        transcript.write_text(json.dumps(_AGY_CALLS_A_TOOL) + "\n")
        return _agy_dispatch(transcript)
    return _claude_child_line("toolu_1")


@pytest.mark.parametrize("transport", [AgentTransport.AGY, AgentTransport.CLAUDE])
def test_a_lead_may_poll_a_child_that_has_been_silent_for_minutes(
    transport: AgentTransport, tmp_path: Path
) -> None:
    clock = FakeClock()
    strategy = _strategy(transport)
    child_line = _child_seen_by_the_reader(transport, tmp_path / "transcript.jsonl")
    lines = [child_line, *[json.dumps(_POLL_LINES[transport])] * 5]
    reader = ProcessLineReader(_EndedProcess(lines), _reader_ctx(transport, strategy), clock)

    read = 0
    for line in reader.read_lines():
        read += 1
        clock.advance(200.0 if line == child_line else 3.0)

    assert read == len(lines)


def _reader_ctx(transport: AgentTransport, strategy: BaseExecutionStrategy) -> ProcessReaderCtx:
    return ProcessReaderCtx(
        config=AgentConfig(cmd="agent", transport=transport),
        policy=TimeoutPolicy(idle_timeout_seconds=300.0, repeated_error_consecutive_threshold=5),
        execution_strategy=strategy,
        liveness_probe=None,
        waiting_listener=None,
        monitor=None,
        workspace_path=None,
    )


def _read_five_polls(transport: AgentTransport, strategy: BaseExecutionStrategy) -> list[str]:
    process = _EndedProcess([json.dumps(_POLL_LINES[transport])] * 5)
    return list(
        ProcessLineReader(process, _reader_ctx(transport, strategy), FakeClock()).read_lines()
    )


@pytest.mark.parametrize("transport", list(_POLL_LINES))
def test_the_reader_lets_a_lead_poll_its_working_child(
    transport: AgentTransport, tmp_path: Path
) -> None:
    strategy = _strategy(transport)
    _start_child(transport, strategy, tmp_path)

    assert len(_read_five_polls(transport, strategy)) == 5


@pytest.mark.parametrize("transport", list(_POLL_LINES))
def test_the_reader_stops_a_lead_that_polls_without_a_child(transport: AgentTransport) -> None:
    with pytest.raises(IdleStreamTimeoutError, match="repeated the same"):
        _read_five_polls(transport, _strategy(transport))


def test_codex_children_are_working_until_each_has_ended() -> None:
    strategy = _strategy(AgentTransport.CODEX)
    strategy.observe_line(_codex_spawn("thread-1"))
    strategy.observe_line(_codex_spawn("thread-2"))
    strategy.observe_line(_CODEX_CHILD_ENDED)
    assert strategy.children_are_working()

    strategy.observe_line(_CODEX_CHILD_ENDED)
    assert not strategy.children_are_working()


def _codex_collab(tool: str, thread_id: str, status: str) -> str:
    return _codex_item(
        "item.completed",
        type="collab_tool_call",
        tool=tool,
        receiver_thread_ids=[thread_id],
        agents_states={thread_id: {"status": status}},
        status="completed",
    )


@pytest.mark.parametrize("status", ["completed", "errored", "shutdown", "interrupted", "not_found"])
def test_a_codex_child_reported_as_ended_by_a_wait_no_longer_counts(status: str) -> None:
    strategy = _strategy(AgentTransport.CODEX)
    strategy.observe_line(_codex_collab("spawn_agent", "thread-1", "pending_init"))
    strategy.observe_line(_codex_collab("wait", "thread-1", "running"))
    assert strategy.children_are_working()

    strategy.observe_line(_codex_collab("wait", "thread-1", status))
    assert not strategy.children_are_working()


def test_a_codex_child_that_never_reports_its_end_counts_for_a_limited_time() -> None:
    clock = FakeClock()
    children = CodexChildren(clock=clock.monotonic)
    children.observe_line(_codex_spawn("thread-1"))

    clock.advance(1799.0)
    assert children.any_working()
    children.observe_line(_codex_collab("send_input", "thread-1", "running"))
    clock.advance(1799.0)
    assert children.any_working()
    clock.advance(1.0)
    assert not children.any_working()


def test_a_codex_child_given_more_work_after_its_end_counts_again() -> None:
    strategy = _strategy(AgentTransport.CODEX)
    strategy.observe_line(_codex_spawn("thread-1"))
    strategy.observe_line(_CODEX_CHILD_ENDED)

    strategy.observe_line(
        _codex_item("item.completed", type="sub_agent_activity", kind="interacted")
    )

    assert strategy.children_are_working()


def test_a_child_silent_for_the_idle_limit_no_longer_counts_as_working() -> None:
    clock = FakeClock()
    children = WorkingChildren(clock=clock.monotonic, silence_limit_seconds=IDLE_TIMEOUT_SECONDS)
    children.note_activity("child")

    clock.advance(IDLE_TIMEOUT_SECONDS - 1)
    assert children.any_working()
    clock.advance(1)
    assert not children.any_working()


def test_an_agy_child_whose_transcript_stopped_growing_no_longer_counts(tmp_path: Path) -> None:
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(json.dumps(_AGY_CALLS_A_TOOL) + "\n")
    os.utime(transcript, (1000.0, 1000.0))
    now = [1000.0 + IDLE_TIMEOUT_SECONDS - 1]
    runs = AgyWorkerRuns(clock=lambda: now[0])
    runs.observe_line(_agy_dispatch(transcript))

    assert runs.any_working()
    now[0] += 1
    assert not runs.any_working()


def test_agy_children_report_the_age_of_their_newest_transcript_entry(tmp_path: Path) -> None:
    now = 10_000.0
    runs = AgyWorkerRuns(clock=lambda: now)
    assert runs.seconds_since_progress() is None

    for name, age in (("older", 200.0), ("newer", 40.0)):
        transcript = tmp_path / name
        transcript.touch()
        os.utime(transcript, (now - age, now - age))
        runs.observe_line(
            json.dumps(
                {
                    "step_update": {
                        "step_type": "subagent",
                        "subagent_info": {"subagents": [{"log_uri": transcript.as_uri()}]},
                    }
                }
            )
        )
    assert runs.seconds_since_progress() == pytest.approx(40.0)

    (tmp_path / "newer").unlink()
    assert runs.seconds_since_progress() == pytest.approx(200.0)


@pytest.mark.parametrize("transport", [AgentTransport.AGY, AgentTransport.PI])
def test_the_strategy_reports_when_a_child_last_made_progress(
    transport: AgentTransport, tmp_path: Path
) -> None:
    strategy = _strategy(transport)
    assert strategy.seconds_since_child_progress() is None

    _start_child(transport, strategy, tmp_path)
    assert strategy.children_are_working()

    age = strategy.seconds_since_child_progress()
    assert age is not None
    assert age < IDLE_TIMEOUT_SECONDS


@pytest.mark.parametrize("transport", [AgentTransport.AGY, AgentTransport.PI])
def test_the_strategy_reports_how_long_its_children_have_been_quiet(
    transport: AgentTransport, tmp_path: Path
) -> None:
    strategy = _strategy(transport)
    assert strategy.child_quiet_seconds() is None

    _start_child(transport, strategy, tmp_path)
    assert strategy.children_are_working()

    quiet = strategy.child_quiet_seconds()
    assert quiet is not None
    assert quiet < IDLE_TIMEOUT_SECONDS
