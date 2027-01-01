from __future__ import annotations

import io
import json
import threading
from itertools import pairwise
from queue import Queue
from typing import TYPE_CHECKING, NamedTuple

import pytest
from loguru import logger

from ralph.agents.execution_state import OpenCodeExecutionStrategy, strategy_for_transport
from ralph.agents.execution_state.working_children import WorkingChildren
from ralph.agents.idle_watchdog import TimeoutPolicy, WaitingStatusKind
from ralph.agents.invoke import IdleStreamTimeoutError, ProcessReaderCtx, read_lines_from_process
from ralph.agents.invoke.opencode_subagent_sessions import OpenCodeChildPart
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.display.subscriber import PipelineSubscriber
from ralph.process.child_liveness import ChildLivenessRegistry
from ralph.process.liveness import FakeLivenessProbe
from ralph.timeout_defaults import IDLE_TIMEOUT_SECONDS, MAX_SESSION_SECONDS

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from ralph.agents.idle_watchdog import WaitingStatusEvent

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_known_end_of_a_turn_changes_no_stop": (
        "the time and the numbers of the stop must still be equal; its text now names the model "
        "or a tool call once the last subagent is known to have ended its turn"
    ),
    "test_without_a_working_subagent_no_working_subagent_is_claimed": (
        "the lead's step is open and no subagent is known, so the bar now says that the model or "
        "a tool call is open instead of no sign of work; still no working subagent is claimed"
    ),
    "test_a_lead_whose_subagents_work_is_shown_as_waiting": (
        "it expected only that the subagents are active; the bar now also says how long the lead "
        "has waited"
    ),
    "test_the_wait_adds_no_log_line_to_those_about_the_subagents": (
        "it expected the 30-second line with store counts at INFO, which told a user nothing; "
        "that line is now a DEBUG line, and the waiting report is the only text about the wait"
    ),
    "test_retries_without_an_answer_still_use_up_the_limit": (
        "with a retry every 500 s the three waits added up to exactly the 600 s limit, so one poll "
        "more or less moved the stop to the next wait; a retry every 520 s uses the limit up "
        "within the third wait, and the expected stop time is unchanged"
    ),
}

_LEAD = "ses_d38809583ffeEGKvO1WN5fm3X9"
_CHILDREN = {
    "ses_d387deedfffemE1MWmfYhzQwVk": ("general", "Measure Cucumber and Python suite costs"),
    "ses_d387dc9acffepZcpd67YKBo5ZK": ("general", "Time the non-suite CI gate steps"),
    "ses_d387dc6f8ffeKTxgMCJ0cgzm7G": ("explore", "Analyze browser test cost drivers"),
}
_FIRST = next(iter(_CHILDREN))
_POLL_SECONDS = 5.0


def _lead_event(kind: str, **part: object) -> str:
    event = {"type": kind, "sessionID": _LEAD, "part": {"messageID": "msg_1", **part}}
    return json.dumps(event) + "\n"


_LEAD_STARTS_ITS_TASKS = (
    _lead_event("step_start", type="step-start"),
    _lead_event("text", type="text", text="Let me dispatch parallel diagnostic agents."),
)


class _Shown(NamedTuple):
    at: float
    kind: WaitingStatusKind
    line: str | None
    status: str | None


class _Run(NamedTuple):
    shown: list[_Shown]
    ended_at: float
    stopped_by: str

    def first(self, kind: WaitingStatusKind) -> _Shown:
        return next(event for event in self.shown if event.kind is kind)

    def lines_until(self, at: float) -> list[str]:
        return [event.line for event in self.shown if event.line is not None and event.at <= at]


def _every(seconds: int, *, until: int, start: int = 10) -> list[float]:
    return [float(at) for at in range(start, until, seconds)]


def _run(
    root: Path,
    writes: dict[str, list[float]],
    *,
    turn_ends: dict[str, float] | None = None,
    lead_lines: Sequence[str] = _LEAD_STARTS_ITS_TASKS,
    later_lead_lines: Sequence[tuple[float, str]] = (),
    max_session_seconds: float | None = MAX_SESSION_SECONDS,
) -> _Run:
    clock = FakeClock(start=0.0)
    pending = [(0.0, line) for line in lead_lines] + list(later_lead_lines)
    changed = threading.Condition()
    lead_is_quiet: bool = False
    polled_at = -1.0
    reader: threading.Thread | None = None

    def _line_is_due() -> bool:
        return bool(pending) and pending[0][0] <= polled_at

    def _lead_has_nothing_to_say() -> bool:
        return handle.returncode is not None or (lead_is_quiet and not _line_is_due())

    def _lead_may_go_on() -> bool:
        return _line_is_due() or handle.returncode is not None

    class _Stdout:
        def __iter__(self) -> _Stdout:
            nonlocal reader
            reader = threading.current_thread()
            return self

        def __next__(self) -> str:
            nonlocal lead_is_quiet
            with changed:
                lead_is_quiet = True
                changed.notify_all()
                changed.wait_for(_lead_may_go_on)
                if not _line_is_due():
                    raise StopIteration
                lead_is_quiet = False
                return pending.pop(0)[1]

    class _Handle:
        returncode: int | None = None
        stdout = _Stdout()
        stderr = io.StringIO()
        pid = 999_998

        def terminate(self, grace_period_s: float | None = None, **_kwargs: object) -> None:
            del grace_period_s
            with changed:
                self.returncode = -15
                changed.notify_all()

        def wait(self, timeout: float | None = None) -> int | None:
            del timeout
            return self.returncode

        def poll(self) -> int | None:
            nonlocal polled_at
            waits_left = 100
            with changed:
                polled_at = clock.monotonic()
                changed.notify_all()
                while not changed.wait_for(_lead_has_nothing_to_say, 0.1):
                    waits_left -= 1
                    if reader is None and not waits_left:
                        pytest.fail("no thread started to read the output of the program")
                    if reader is not None and not reader.is_alive():
                        pytest.fail("the thread that reads the output of the program has died")
            return self.returncode

    handle = _Handle()

    class _Store:
        def fetch(self, parent_session_id: str, since_ms: int) -> list[OpenCodeChildPart]:
            del since_ms
            assert parent_session_id == _LEAD
            now = clock.monotonic()
            parts = [
                (at, child, "tool:bash") for child, moments in writes.items() for at in moments
            ]
            parts += [(at, child, "turn-end") for child, at in (turn_ends or {}).items()]
            return [
                OpenCodeChildPart(child, *_CHILDREN[child], f"{child}-{at}-{kind}", kind, int(at))
                for at, child, kind in sorted(parts)
                if now - 2 * _POLL_SECONDS < at <= now
            ]

        def close(self) -> None:
            return

    subscriber = PipelineSubscriber(
        queue=Queue(), workspace_root=root, run_id="run", clock=clock.monotonic
    )
    shown: list[_Shown] = []

    def _listen(event: WaitingStatusEvent) -> None:
        line_before = subscriber.waiting_status_line
        subscriber.record_waiting_status(event, agent_name="opencode")
        line = subscriber.waiting_status_line
        new_line = None if line == line_before else line
        shown.append(_Shown(clock.monotonic(), event.kind, new_line, subscriber.waiting_detail))

    registry = ChildLivenessRegistry(
        progress_ttl=45.0,
        heartbeat_ttl=15.0,
        stale_label_ttl=10.0,
        exit_reconcile=5.0,
        now=clock.monotonic,
    )
    with pytest.raises(IdleStreamTimeoutError) as stop:
        list(
            read_lines_from_process(
                handle,
                ctx=ProcessReaderCtx(
                    config=AgentConfig(cmd="opencode", transport=AgentTransport.OPENCODE),
                    policy=TimeoutPolicy(
                        idle_timeout_seconds=IDLE_TIMEOUT_SECONDS,
                        idle_poll_interval_seconds=_POLL_SECONDS,
                        max_session_seconds=max_session_seconds,
                    ),
                    execution_strategy=OpenCodeExecutionStrategy(registry=registry),
                    liveness_probe=FakeLivenessProbe(active=False),
                    opencode_child_part_source=_Store(),
                    waiting_listener=_listen,
                ),
                _clock=clock,
            )
        )
    return _Run(shown, clock.monotonic(), str(stop.value))


@pytest.mark.timeout_seconds(10)
def test_a_lead_whose_subagents_work_is_shown_as_waiting(tmp_path: Path) -> None:
    run = _run(tmp_path, {child: _every(20, until=1500) for child in _CHILDREN})

    entered = run.first(WaitingStatusKind.ENTERED)
    assert entered.at == pytest.approx(IDLE_TIMEOUT_SECONDS, abs=2 * _POLL_SECONDS)
    assert entered.status == "subagents, active, 5 min so far"
    working = [event for event in run.shown if entered.at < event.at < 1500]
    assert {event.kind for event in working} == {
        WaitingStatusKind.PROGRESS,
        WaitingStatusKind.SUBAGENT_PROGRESS,
    }
    told = [event for event in working if event.line is not None]
    assert told
    assert all("3 subagents are working" in str(event.line) for event in told)
    gaps = [later.at - earlier.at for earlier, later in pairwise(told)]
    assert min(gaps) >= 120.0
    assert all(str(event.status).startswith("subagents, active, ") for event in working)
    assert working[-1].status == "subagents, active, 24 min so far"


@pytest.mark.timeout_seconds(10)
@pytest.mark.parametrize("seconds_between_writes", [20, 100, 280])
def test_the_visible_wait_uses_up_no_limit(tmp_path: Path, seconds_between_writes: int) -> None:
    writes = _every(seconds_between_writes, until=4000)

    run = _run(tmp_path, {_FIRST: writes}, max_session_seconds=None)

    assert run.ended_at == pytest.approx(
        writes[-1] + IDLE_TIMEOUT_SECONDS + 600.0, abs=4 * _POLL_SECONDS
    )
    assert not any("STOP NEAR" in line for line in run.lines_until(writes[-1]))
    assert not any("writes nothing" in line for line in run.lines_until(writes[-1]))


@pytest.mark.timeout_seconds(10)
def test_silent_subagents_use_the_limit_only_while_they_are_silent(tmp_path: Path) -> None:
    first, second = _every(20, until=1000), _every(20, start=1500, until=3000)

    run = _run(tmp_path, {_FIRST: first + second}, max_session_seconds=None)

    silent_wait = second[0] - first[-1] - IDLE_TIMEOUT_SECONDS
    assert run.ended_at == pytest.approx(
        second[-1] + IDLE_TIMEOUT_SECONDS + 600.0 - silent_wait, abs=6 * _POLL_SECONDS
    )
    assert [event.kind for event in run.shown].count(WaitingStatusKind.ENTERED) == 1


@pytest.mark.timeout_seconds(10)
def test_the_wait_adds_no_log_line_to_those_about_the_subagents(tmp_path: Path) -> None:
    logged: list[str] = []
    sink = logger.add(logged.append, level="DEBUG", format="{level}|{message}")
    try:
        _run(tmp_path, {_FIRST: _every(20, until=1500)})
    finally:
        logger.remove(sink)

    while_working = logged[: next(i for i, line in enumerate(logged) if "FIRE" in line)]
    assert any("store update" in line for line in while_working if line.startswith("DEBUG|"))
    shown = [line for line in while_working if not line.startswith("DEBUG|")]
    assert len(shown) == 1
    assert shown[0].startswith("INFO|opencode subagent started")


@pytest.mark.timeout_seconds(10)
def test_a_subagent_whose_turn_ended_is_no_longer_counted(tmp_path: Path) -> None:
    first, second, third = _CHILDREN
    run = _run(
        tmp_path,
        {
            first: _every(20, until=700),
            second: _every(20, until=700),
            third: _every(20, until=1500),
        },
        turn_ends={first: 700.0, second: 701.0},
    )

    told = [event for event in run.shown if event.line is not None and event.at < 1500]
    before = [str(event.line) for event in told if 300 < event.at < 700]
    after = [str(event.line) for event in told if event.at > 710]
    assert before
    assert after
    assert all("3 subagents are working" in line for line in before[1:])
    assert all("1 subagent is working" in line for line in after)


_NO_OPEN_STEP = (
    *_LEAD_STARTS_ITS_TASKS,
    _lead_event("step_finish", type="step-finish", reason="stop"),
)


@pytest.mark.timeout_seconds(10)
def test_a_pause_of_the_subagents_does_not_end_the_wait_without_an_open_step(
    tmp_path: Path,
) -> None:
    run = _run(tmp_path, {_FIRST: _every(100, until=1500)}, lead_lines=_NO_OPEN_STEP)

    entered = run.first(WaitingStatusKind.ENTERED)
    assert entered.at == pytest.approx(IDLE_TIMEOUT_SECONDS, abs=2 * _POLL_SECONDS)
    kinds = [event.kind for event in run.shown if event.at < 1500]
    assert kinds.count(WaitingStatusKind.ENTERED) == 1
    assert WaitingStatusKind.EXITED not in kinds


@pytest.mark.timeout_seconds(10)
@pytest.mark.parametrize("lead_lines", [_LEAD_STARTS_ITS_TASKS, _NO_OPEN_STEP])
def test_the_wait_is_over_when_every_turn_has_ended(
    tmp_path: Path, lead_lines: tuple[str, ...]
) -> None:
    run = _run(
        tmp_path,
        {_FIRST: _every(20, until=700)},
        turn_ends={_FIRST: 700.0},
        lead_lines=lead_lines,
    )

    assert run.first(WaitingStatusKind.EXITED).at == pytest.approx(700.0, abs=2 * _POLL_SECONDS)
    assert not any("is working" in str(event.line) for event in run.shown if event.at > 710)


@pytest.mark.timeout_seconds(10)
def test_many_silent_stretches_charge_only_their_own_length(tmp_path: Path) -> None:
    writes = _every(320, until=3300)

    run = _run(tmp_path, {_FIRST: writes}, max_session_seconds=None)

    silent_waits = (len(writes) - 1) * (320 - IDLE_TIMEOUT_SECONDS)
    assert run.ended_at == pytest.approx(
        writes[-1] + IDLE_TIMEOUT_SECONDS + 600.0 - silent_waits, abs=1.0
    )


@pytest.mark.timeout_seconds(10)
@pytest.mark.parametrize("lead_lines", [_LEAD_STARTS_ITS_TASKS, _NO_OPEN_STEP])
@pytest.mark.parametrize("max_session_seconds", [None, 1200.0])
def test_a_known_end_of_a_turn_changes_no_stop(
    tmp_path: Path, lead_lines: tuple[str, ...], max_session_seconds: float | None
) -> None:
    def _stop(writes: list[float], turn_ends: dict[str, float]) -> tuple[float, str]:
        run = _run(
            tmp_path,
            {_FIRST: writes},
            turn_ends=turn_ends,
            lead_lines=lead_lines,
            max_session_seconds=max_session_seconds,
        )
        return run.ended_at, run.stopped_by.rpartition(" without producing output")[2]

    writes = _every(100, until=700)
    known_end = _stop(writes, {_FIRST: 700.0})
    assert known_end == _stop([*writes, 700.0], {})


@pytest.mark.timeout_seconds(10)
def test_without_a_working_subagent_no_working_subagent_is_claimed(tmp_path: Path) -> None:
    run = _run(tmp_path, {})

    waiting = [event for event in run.shown if event.status is not None]
    assert waiting
    assert all(str(event.status).startswith("model or tool call open") for event in waiting)
    assert not any("working" in line for line in run.lines_until(run.ended_at))


@pytest.mark.timeout_seconds(10)
def test_the_wait_ends_when_the_lead_continues(tmp_path: Path) -> None:
    result = _lead_event("text", type="text", text="All three agents have reported.")

    run = _run(tmp_path, {_FIRST: _every(20, until=700)}, later_lead_lines=[(700.0, result)])

    exited = run.first(WaitingStatusKind.EXITED)
    assert exited.at == pytest.approx(700.0, abs=4 * _POLL_SECONDS)
    assert exited.status is None


def test_only_subagents_that_still_work_are_counted() -> None:
    clock = FakeClock(start=0.0)
    children = WorkingChildren(clock=clock.monotonic)
    children.note_activity("silent")
    clock.advance(200.0)
    children.note_activity("ended")
    children.note_activity("working")
    children.note_end("ended")

    assert children.working_count() == 2
    clock.advance(101.0)
    assert children.working_count() == 1


def test_the_strategy_counts_the_subagents_of_the_store() -> None:
    strategy = OpenCodeExecutionStrategy()

    assert strategy.working_child_count() == 0
    for child in (*_CHILDREN, _FIRST):
        strategy.record_native_child_progress(child)

    assert strategy.working_child_count() == 3


_OPEN_STEP = (
    _lead_event("step_start", type="step-start"),
    _lead_event("text", type="text", text="Let me look at the documentation first."),
)
_LONG_TOOL_CALL_ENDS = _lead_event(
    "tool_use",
    type="tool",
    tool="webfetch",
    callID="call_1",
    state={"status": "completed", "input": {}, "output": "page"},
)


@pytest.mark.timeout_seconds(10)
@pytest.mark.parametrize("later", [(), ((700.0, _LONG_TOOL_CALL_ENDS),)])
def test_an_open_step_without_output_claims_neither_the_model_nor_a_tool_call(
    tmp_path: Path, later: tuple[tuple[float, str], ...]
) -> None:
    run = _run(tmp_path, {}, lead_lines=_OPEN_STEP, later_lead_lines=later)

    entered = run.first(WaitingStatusKind.ENTERED)
    assert "is waiting for the model or a tool call to finish, last activity 5 min ago" in str(
        entered.line
    )
    assert entered.status == "model or tool call open, quiet 5 min"
    told = run.lines_until(699.0)
    assert any("is still waiting for the model or a tool call to finish" in line for line in told)
    assert not any("background work" in line for line in told)


@pytest.mark.timeout_seconds(10)
def test_a_known_subagent_is_named_even_when_it_is_silent(tmp_path: Path) -> None:
    run = _run(tmp_path, {_FIRST: _every(20, until=100)})

    told = [str(event.line) for event in run.shown if event.line is not None]
    assert told
    assert not any("the model or a tool call" in line for line in told)
    assert not any("tool call open" in str(event.status) for event in run.shown)


@pytest.mark.parametrize("transport", list(AgentTransport))
def test_only_opencode_reports_an_open_step(transport: AgentTransport) -> None:
    strategy = strategy_for_transport(transport)

    for line in _OPEN_STEP:
        strategy.observe_line(line)

    assert strategy.step_is_open() is (transport is AgentTransport.OPENCODE)


_THINKING_SECONDS = (340, 135, 293, 331, 493, 327, 442, 347, 204, 364)


def _step(message: str, *, start: float, end: float, kind: str = "text") -> list[tuple[float, str]]:
    content = {
        "text": _lead_event("text", type="text", text="The next part is clear.", messageID=message),
        "tool": _lead_event(
            "tool_use", type="tool", tool="read", messageID=message, state={"status": "completed"}
        ),
    }[kind]
    return [
        (start, _lead_event("step_start", type="step-start", messageID=message)),
        (end, content),
        (end, _lead_event("step_finish", type="step-finish", reason="stop", messageID=message)),
    ]


@pytest.mark.timeout_seconds(20)
@pytest.mark.parametrize("kind", ["text", "tool"])
def test_long_thoughts_that_end_in_an_answer_are_not_added_up(tmp_path: Path, kind: str) -> None:
    lines: list[tuple[float, str]] = []
    now = 0.0
    for number, seconds in enumerate(_THINKING_SECONDS):
        lines += _step(f"msg_{number}", start=now, end=now + seconds, kind=kind)
        now += seconds
    endless = (now, _lead_event("step_start", type="step-start", messageID="msg_endless"))

    run = _run(tmp_path, {}, lead_lines=(), later_lead_lines=[*lines, endless])

    alone = _run(tmp_path, {}, lead_lines=(endless[1],))
    assert run.ended_at - now == pytest.approx(alone.ended_at, abs=2 * _POLL_SECONDS)
    assert run.stopped_by == alone.stopped_by


_ABORTED_CALL = _lead_event(
    "tool_use",
    type="tool",
    tool="read",
    state={
        "status": "error",
        "error": "Tool execution aborted",
        "metadata": {"interrupted": True},
    },
)
_RUNNING_CALL = _lead_event("tool_use", type="tool", tool="read", state={"status": "running"})
_UNFINISHED_TEXT = _lead_event("text", type="text", text="The next part")
_STEP_STARTS = _lead_event("step_start", type="step-start")
_EMPTY_END = _lead_event("step_finish", type="step-finish", reason="unknown")


@pytest.mark.timeout_seconds(20)
@pytest.mark.parametrize(
    "between",
    [
        (),
        (_RUNNING_CALL,),
        (_ABORTED_CALL,),
        (_EMPTY_END,),
        (_ABORTED_CALL, _EMPTY_END),
        (_UNFINISHED_TEXT, _STEP_STARTS, _EMPTY_END),
    ],
)
def test_retries_without_an_answer_still_use_up_the_limit(
    tmp_path: Path, between: tuple[str, ...]
) -> None:
    retries = [(at, line) for at in (520.0, 1040.0, 1560.0) for line in (*between, _STEP_STARTS)]

    run = _run(tmp_path, {}, lead_lines=(_STEP_STARTS,), later_lead_lines=retries)

    assert run.ended_at == pytest.approx(1500.0, abs=4 * _POLL_SECONDS)


@pytest.mark.timeout_seconds(20)
def test_a_call_that_failed_in_a_finished_step_is_an_answer(tmp_path: Path) -> None:
    failed = {"status": "error", "error": "File not found"}
    answer = (
        _lead_event("tool_use", type="tool", tool="read", state=failed),
        _lead_event("step_finish", type="step-finish", reason="tool-calls"),
    )
    steps = [(at, line) for at in (700.0, 1400.0) for line in (*answer, _STEP_STARTS)]

    run = _run(tmp_path, {}, lead_lines=(_STEP_STARTS,), later_lead_lines=steps)

    assert run.ended_at == pytest.approx(2300.0, abs=2 * _POLL_SECONDS)


@pytest.mark.timeout_seconds(20)
def test_answers_do_not_give_back_the_wait_for_a_silent_subagent(tmp_path: Path) -> None:
    answers = [
        line
        for number, start in enumerate((0.0, 500.0, 1000.0, 1500.0))
        for line in _step(f"msg_{number}", start=start, end=start + 499.0)
    ]

    run = _run(tmp_path, {_FIRST: [10.0]}, lead_lines=(), later_lead_lines=answers)

    assert run.ended_at == pytest.approx(1810.0, abs=2 * _POLL_SECONDS)


@pytest.mark.timeout_seconds(20)
def test_a_finished_tool_call_counts_before_its_step_ends(tmp_path: Path) -> None:
    finished = _lead_event("tool_use", type="tool", tool="read", state={"status": "completed"})
    calls = [(at, finished) for at in (700.0, 1400.0, 2100.0)]

    run = _run(tmp_path, {}, lead_lines=(_STEP_STARTS,), later_lead_lines=calls)

    assert run.ended_at == pytest.approx(3000.0, abs=2 * _POLL_SECONDS)


@pytest.mark.timeout_seconds(20)
def test_the_wait_for_a_working_subagent_is_not_given_back_twice(tmp_path: Path) -> None:
    answer = [line for line in _step("msg_1", start=0.0, end=1000.0) if line[0] > 0.0]
    endless = (1000.0, _lead_event("step_start", type="step-start", messageID="msg_endless"))

    run = _run(
        tmp_path,
        {_FIRST: _every(20, until=900, start=450)},
        lead_lines=(_lead_event("step_start", type="step-start", messageID="msg_1"),),
        later_lead_lines=[*answer, endless],
    )

    assert run.ended_at == pytest.approx(1900.0, abs=2 * _POLL_SECONDS)


def _slow_reads(paths: Sequence[str], *, seconds_each: float) -> list[tuple[float, str]]:
    lines: list[tuple[float, str]] = []
    for number, path in enumerate(paths):
        message = f"msg_{number}"
        start, end = number * seconds_each, (number + 1) * seconds_each - 1.0
        state = {"status": "completed", "input": {"filePath": path}, "output": "the same"}
        call = _lead_event(
            "tool_use",
            type="tool",
            tool="read",
            messageID=message,
            callID=f"call_{number}",
            state=state,
        )
        step_end = _lead_event(
            "step_finish", type="step-finish", reason="tool-calls", messageID=message
        )
        lines += [
            (start, _lead_event("step_start", type="step-start", messageID=message)),
            (end, call),
            (end, step_end),
        ]
    return lines


@pytest.mark.timeout_seconds(20)
def test_finished_calls_that_repeat_are_still_stopped_as_a_loop(tmp_path: Path) -> None:
    reads = _slow_reads(["a.py"] * 15, seconds_each=350.0)

    run = _run(tmp_path, {}, lead_lines=(), later_lead_lines=reads)

    assert "identical-tool-call loop" in run.stopped_by
    assert run.ended_at < 2000.0


@pytest.mark.timeout_seconds(20)
def test_finished_calls_without_progress_still_end_at_the_session_limit(tmp_path: Path) -> None:
    reads = _slow_reads([f"{number}.py" for number in range(20)], seconds_each=350.0)

    run = _run(tmp_path, {}, lead_lines=(), later_lead_lines=reads)

    assert "max session wall-clock" in run.stopped_by
    assert run.ended_at == pytest.approx(MAX_SESSION_SECONDS, abs=2 * _POLL_SECONDS)


@pytest.mark.timeout_seconds(20)
def test_a_stop_while_only_the_model_thinks_speaks_of_no_subagents(tmp_path: Path) -> None:
    run = _run(tmp_path, {}, lead_lines=_OPEN_STEP)

    told = f"{run.stopped_by} {run.lines_until(run.ended_at)[-1]}"
    assert "waited for the model or a tool call" in run.stopped_by
    assert "waiting for the model or a tool call is limited to 10 min" in told
    assert "child" not in run.stopped_by.partition("(")[0]
    assert "background work" not in told


@pytest.mark.timeout_seconds(20)
def test_a_stop_while_a_subagent_is_silent_speaks_of_background_work(tmp_path: Path) -> None:
    run = _run(tmp_path, {_FIRST: [10.0]})

    assert "waited for its background work" in run.stopped_by
    assert "waiting for background work is limited to" in run.lines_until(run.ended_at)[-1]
    assert "the model or a tool call" not in run.stopped_by
