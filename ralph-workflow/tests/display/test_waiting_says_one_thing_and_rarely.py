from __future__ import annotations

import re
from dataclasses import replace
from io import StringIO
from itertools import pairwise
from queue import Queue
from typing import TYPE_CHECKING

import pytest
from loguru import logger
from rich.console import Console

from ralph.agents.execution_state import AgentExecutionState
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WatchdogVerdict,
)
from ralph.agents.idle_watchdog.timeout_policy import TimeoutProfile
from ralph.agents.timeout_clock import FakeClock
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.display.status_bar import StatusBarModel, render_status_bar, with_live_attention
from ralph.display.subscriber import PipelineSubscriber
from ralph.pipeline.state import PipelineState
from ralph.process.child_liveness import AliveBy
from ralph.timeout_defaults import IDLE_TIMEOUT_SECONDS, MAX_SESSION_SECONDS

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from ralph.agents.idle_watchdog import WaitingStatusEvent
    from ralph.display.snapshot import PipelineSnapshot

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_shown_time_counts_from_later_work_of_a_subagent": (
        "the bar counted up from 7 s between two reports although the subagents went on working; "
        "it now calls work within the report interval active"
    ),
    "test_the_line_says_who_waits_how_long_and_what_is_left": (
        "both lines now also state the time since the last activity, not only since the wait began"
    ),
    "test_the_end_of_the_wait_is_reported_and_the_next_wait_starts_anew": (
        "the line of the next wait now also states the time since the last activity"
    ),
    "test_a_long_wait_with_signs_of_work_is_not_called_stalled": (
        "the bar left out the 5 silent minutes before the wait; it now shows all 15"
    ),
    "test_a_subagent_that_waits_for_its_own_command_is_shown_as_waiting": (
        "the bar left out the 5 silent minutes before the wait; it now shows all 15"
    ),
    "test_a_run_that_ends_during_a_wait_leaves_no_wait_behind": (
        "the last line left out the 5 silent minutes before the wait; it now counts all 11"
    ),
    "test_two_runs_of_the_same_agent_do_not_share_their_wait": (
        "the line left out the 5 silent minutes before the wait; it now counts all 9"
    ),
}

_AGENT = "agy/gemini"
_LIMIT = 1800.0
_PRODUCTION = TimeoutPolicy(
    idle_timeout_seconds=IDLE_TIMEOUT_SECONDS, max_session_seconds=MAX_SESSION_SECONDS
)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class _Wait:
    def __init__(
        self,
        root: Path,
        *,
        alive_by: AliveBy | None = AliveBy.OS_DESCENDANT_BUSY,
        children: int = 0,
        max_session_seconds: float | None = None,
        stuck_job_seconds: float | None = None,
        policy: TimeoutPolicy | None = None,
    ) -> None:
        self.corroboration = CorroborationSnapshot(
            alive_by=alive_by, scoped_child_active=True, working_child_count=children
        )
        self.clock = FakeClock()
        self._snapshots: Queue[PipelineSnapshot] = Queue()
        self._console = Console(
            file=StringIO(), record=True, force_terminal=True, width=400, color_system="truecolor"
        )
        self._subscriber = PipelineSubscriber(
            queue=self._snapshots, workspace_root=root, run_id="run", clock=self.clock.monotonic
        )
        self._display = ParallelDisplay(
            make_display_context(console=self._console, env={}), subscriber=self._subscriber
        )
        self._subscriber.notify(PipelineState(phase="development", budget_caps={"iteration": 1}))
        self._policy = policy or TimeoutPolicy(
            idle_timeout_seconds=1.0,
            drain_window_seconds=0.0,
            max_waiting_on_child_seconds=_LIMIT,
            max_waiting_on_child_no_progress_seconds=600.0,
            os_descendant_only_ceiling_seconds=None,
            stuck_job_sub_ceiling_seconds=stuck_job_seconds,
            max_session_seconds=max_session_seconds,
            waiting_status_interval_seconds=30.0,
            suspect_waiting_on_child_seconds=None,
            no_progress_quiet_seconds=None,
            no_output_at_start_seconds=None,
        )
        self.watchdog = self.new_invocation()
        self.verdict = WatchdogVerdict.CONTINUE
        self.lines: list[tuple[int, str]] = []
        self.colours: list[str] = []

    def new_invocation(self) -> IdleWatchdog:
        watchdog = IdleWatchdog(
            self._policy,
            self.clock,
            listener=self._listen,
            corroborator=lambda: self.corroboration,
        )
        watchdog.record_invocation_start()
        return watchdog

    def begin_attempt(self) -> None:
        self._subscriber.begin_invocation()

    def status_bar(self) -> str:
        model = StatusBarModel(workspace_root="/r", phase_label="Development", phase_style="")
        context = make_display_context(console=self._console, env={})
        return render_status_bar(with_live_attention(model, self._display), context).plain

    def _listen(self, event: WaitingStatusEvent) -> None:
        self._subscriber.record_waiting_status(event, unit_id=_AGENT, agent_name=_AGENT)

    def run(self, seconds: int) -> list[str]:
        shown = len(self.lines)
        for _ in range(seconds):
            self.clock.advance(1.0)
            self.verdict = self.watchdog.evaluate(
                classify_quiet=lambda: AgentExecutionState.WAITING_ON_CHILD
            )
            self.collect()
        return [line for _, line in self.lines[shown:]]

    def collect(self) -> None:
        while not self._snapshots.empty():
            self._display.emit_snapshot(self._snapshots.get_nowait())
            for styled in self._console.export_text(styles=True).splitlines():
                line = _ANSI.sub("", styled).rstrip()
                if "[waiting]" in line:
                    self.lines.append((int(self.clock.monotonic()), line))
                    self.colours.append(_ANSI.findall(styled.partition("[waiting]")[0])[-1])


def test_an_unchanged_wait_is_reported_less_and_less_often(tmp_path: Path) -> None:
    wait = _Wait(tmp_path)

    wait.run(1500)

    times = [at for at, _ in wait.lines]
    gaps = [later - earlier for earlier, later in pairwise(times)]
    assert gaps == [120, 120, 120, 120, 120, 300, 300]


def test_the_line_says_who_waits_how_long_and_what_is_left(tmp_path: Path) -> None:
    wait = _Wait(tmp_path)

    started, later = wait.run(125)

    assert (
        f"{_AGENT} is waiting for its background work, last activity 1 s ago (0 of 30 min used)"
    ) in started
    assert (
        f"{_AGENT} is still waiting for its background work, last activity 2 min ago "
        "(2 of 30 min used): a process it started is using the CPU"
    ) in later
    assert "agent=" not in later


def test_the_shown_time_counts_from_the_last_activity_not_from_the_wait(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)

    started = wait.run(300)
    at_the_start = wait.status_bar()
    wait.run(80)
    later = wait.status_bar()
    wait.clock.advance(50.0)
    between_two_events = wait.status_bar()

    assert len(started) == 1
    assert "last activity 5 min ago (0 of 30 min used)" in started[0]
    assert "WAITING: busy process, quiet 5 min" in at_the_start
    assert "WAITING: busy process, quiet 6 min" in later
    assert "WAITING: busy process, quiet 7 min" in between_two_events


def test_the_shown_time_counts_from_later_work_of_a_subagent(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = CorroborationSnapshot(
        alive_by=AliveBy.FRESH_PROGRESS,
        scoped_child_active=True,
        working_child_count=2,
        child_quiet_seconds=7.0,
    )

    started = wait.run(300)

    assert "last activity 7 s ago" in started[0]
    assert "WAITING: subagents, active" in wait.status_bar()


def _working_subagents(quiet_seconds: float) -> CorroborationSnapshot:
    return CorroborationSnapshot(
        alive_by=AliveBy.FRESH_PROGRESS,
        scoped_child_active=True,
        working_child_count=2,
        child_quiet_seconds=quiet_seconds,
    )


def test_subagents_that_go_on_working_are_never_called_quiet(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = _working_subagents(2.0)
    wait.run(300)

    bars = []
    for _ in range(95):
        wait.run(1)
        bars.append(wait.status_bar())

    assert all("WAITING: subagents, active" in bar for bar in bars)


def test_subagents_that_fall_silent_are_called_quiet_from_the_next_reports_on(
    tmp_path: Path,
) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = _working_subagents(2.0)
    wait.run(300)

    bars = []
    for silent_for in range(1, 181):
        wait.corroboration = _working_subagents(float(silent_for))
        wait.run(1)
        bars.append(wait.status_bar())

    assert "WAITING: subagents, active" in bars[10]
    assert "WAITING: subagents, quiet 60 s" in bars[59]
    assert "WAITING: subagents, quiet 75 s" in bars[74]
    assert "WAITING: subagents, quiet 3 min" in bars[179]


def test_a_report_that_comes_late_does_not_make_working_subagents_quiet(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = _working_subagents(29.0)
    wait.run(300)

    wait.clock.advance(34.0)
    just_before_the_late_report = wait.status_bar()
    wait.corroboration = _working_subagents(2.0)
    wait.run(1)

    assert "WAITING: subagents, active" in just_before_the_late_report
    assert "WAITING: subagents, active" in wait.status_bar()


def test_a_missing_report_does_not_leave_the_subagents_active_for_ever(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = _working_subagents(2.0)
    wait.run(300)

    wait.clock.advance(90.0)

    assert "WAITING: subagents, quiet 92 s" in wait.status_bar()


def test_the_shown_time_counts_from_a_later_tool_call(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.run(280)
    wait.watchdog.record_mcp_tool_call(tool_name="exec")

    started = wait.run(20)

    assert "last activity 20 s ago" in started[0]


@pytest.mark.parametrize(
    ("alive_by", "children", "evidence"),
    [
        (AliveBy.FRESH_PROGRESS, 0, "its background work is making progress"),
        (AliveBy.FRESH_PROGRESS, 1, "1 subagent is working"),
        (AliveBy.FRESH_PROGRESS, 3, "3 subagents are working"),
        (AliveBy.FRESH_HEARTBEAT_ONLY, 0, "the work is alive but shows no new work"),
        (AliveBy.STALE_LABEL_ONLY, 0, "nothing shows that it is still working"),
        (None, 0, "nothing shows that it is still working"),
    ],
)
def test_the_line_says_what_shows_that_work_goes_on(
    tmp_path: Path, alive_by: AliveBy | None, children: int, evidence: str
) -> None:
    lines = _Wait(tmp_path, alive_by=alive_by, children=children).run(125)

    assert lines[-1].endswith(evidence)


def test_a_change_is_reported_at_once(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, alive_by=AliveBy.FRESH_PROGRESS, children=3)
    wait.run(130)

    wait.corroboration = CorroborationSnapshot(
        alive_by=AliveBy.FRESH_PROGRESS, scoped_child_active=True, working_child_count=1
    )
    fewer = wait.run(31)
    wait.corroboration = CorroborationSnapshot(alive_by=AliveBy.STALE_LABEL_ONLY)
    quiet = wait.run(31)

    assert [line.rpartition(": ")[2] for line in fewer] == ["1 subagent is working"]
    assert len(quiet) == 1
    assert "of 10 min used" in quiet[0]


def test_a_stop_that_is_near_is_said_as_a_warning(tmp_path: Path) -> None:
    wait = _Wait(tmp_path)
    before = wait.run(1490)
    near = wait.run(200)
    stopped = wait.run(111)

    assert not any("STOP NEAR" in line for line in before)
    assert len(near) == 4
    assert all("STOP NEAR" in line for line in near)
    assert f"STOP NEAR: Ralph stops {_AGENT} in about 5 min" in near[0]
    assert f"{_AGENT} is stopped: waiting for background work is limited to 30 min" in stopped[-1]
    calm, warned, failed = wait.colours[0], wait.colours[len(before)], wait.colours[-1]
    assert len({calm, warned, failed}) == 3


def test_with_working_subagents_the_session_limit_is_shown_and_warned_about(
    tmp_path: Path,
) -> None:
    wait = _Wait(tmp_path, alive_by=AliveBy.FRESH_PROGRESS, children=2, policy=_PRODUCTION)
    calm = wait.run(5395)
    near = wait.run(290)
    stopped = wait.run(20)

    assert wait.verdict is WatchdogVerdict.FIRE
    assert all("of 95 min of its run time used" in line for line in calm)
    assert not any("STOP NEAR" in line for line in calm)
    assert len(near) == 5
    assert f"STOP NEAR: Ralph stops {_AGENT} in about 5 min. " in near[0]
    assert len(stopped) == 1
    assert f"{_AGENT} is stopped: one agent run is limited to 95 min" in stopped[0]


def test_with_a_busy_process_the_wait_limit_is_shown_and_warned_about(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    lines = wait.run(2101)

    assert wait.verdict is WatchdogVerdict.FIRE
    assert all("of 30 min used" in line for line in lines[:-1])
    assert "STOP NEAR" in lines[-2]
    assert lines[-1].endswith(
        "waiting for background work is limited to 30 min, and 30 min are used"
    )


def test_the_session_limit_takes_over_when_it_ends_first(tmp_path: Path) -> None:
    lines = _Wait(tmp_path, max_session_seconds=1200.0).run(1199)

    assert all("of 20 min of its run time used" in line for line in lines)
    assert "STOP NEAR" in lines[-1]


def test_a_lost_sign_of_work_names_the_limit_that_applies_now(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.run(790)
    wait.corroboration = CorroborationSnapshot(
        alive_by=AliveBy.CPU_IDLE_WHILE_ALIVE, scoped_child_active=False
    )

    lost = wait.run(31)

    assert len(lost) == 1
    assert (
        "the work is alive but uses no CPU, so the limit is now 10 min instead of 30 min" in lost[0]
    )
    assert "STOP NEAR" in lost[0]


def test_lost_progress_names_the_wait_limit_that_starts_to_run(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, alive_by=AliveBy.FRESH_PROGRESS, children=2, policy=_PRODUCTION)
    wait.run(800)
    wait.corroboration = CorroborationSnapshot(alive_by=AliveBy.STALE_LABEL_ONLY)

    lost = wait.run(31)

    assert len(lost) == 1
    assert "(0 of 10 min used)" in lost[0]
    assert lost[0].endswith(
        "nothing shows that it is still working; now the 10 min limit for waiting ends first"
    )


def test_a_stop_at_the_moment_the_sign_of_work_is_lost_says_why(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.run(790)
    wait.corroboration = CorroborationSnapshot(alive_by=AliveBy.OS_DESCENDANT_ONLY_STALE_PROGRESS)

    stopped = wait.run(1)

    assert wait.verdict is WatchdogVerdict.FIRE
    assert len(stopped) == 1
    assert stopped[0].endswith(
        "is stopped: waiting for background work is limited to 5 min when a process it started"
        " is alive but shows no work, and 8 min are used"
    )


def test_a_stop_without_any_sign_of_work_says_why(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.run(790)
    wait.corroboration = CorroborationSnapshot()

    stopped = wait.run(1)

    assert wait.verdict is WatchdogVerdict.FIRE
    assert len(stopped) == 1
    assert stopped[0].endswith(
        "is stopped: a run that shows no progress is limited to 4 min"
        " (nothing shows that it is still working)"
    )


def test_nothing_follows_the_line_about_the_stop(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.run(2101)
    shown = len(wait.lines)

    wait.watchdog.record_invocation_end()
    wait.collect()

    assert len(wait.lines) == shown


def test_conflict_work_is_judged_by_its_own_limits(tmp_path: Path) -> None:
    wait = _Wait(
        tmp_path,
        policy=TimeoutPolicy(
            profile=TimeoutProfile.ACTIVITY_ONLY,
            idle_timeout_seconds=300.0,
            activity_only_status_interval_seconds=30.0,
            activity_only_operator_cap_seconds=None,
        ),
    )
    busy: list[str] = []
    for _ in range(20):
        wait.watchdog.record_activity()
        busy += wait.run(60)
    quiet = wait.run(290)

    assert busy
    assert not any("STOP NEAR" in line or "waiting for" in line for line in busy)
    assert f"{_AGENT} has been working for 2 min, last activity" in busy[1]
    assert "STOP NEAR" in quiet[-1]
    assert "without activity" in quiet[-1]


def test_the_end_of_the_wait_is_reported_and_the_next_wait_starts_anew(tmp_path: Path) -> None:
    wait = _Wait(tmp_path)
    wait.run(125)

    wait.watchdog.record_activity()
    wait.collect()
    ended = wait.lines[-1][1]
    again = wait.run(5)

    assert f"{_AGENT} is no longer waiting (it waited 2 min)" in ended
    assert len(again) == 1
    assert (
        "is waiting for its background work, last activity 1 s ago (2 of 30 min used)" in again[0]
    )


@pytest.fixture
def _log() -> Iterator[list[tuple[str, str]]]:
    records: list[tuple[str, str]] = []
    handler = logger.add(
        lambda message: records.append(
            (message.record["level"].name, str(message.record["message"]))
        ),
        level="DEBUG",
    )
    yield records
    logger.remove(handler)


def test_internal_names_are_only_in_the_debug_log(
    tmp_path: Path, _log: list[tuple[str, str]]
) -> None:
    wait = _Wait(tmp_path)

    lines = wait.run(200)

    assert not re.search(r"alive_by|os_descendant|workspace_events|cumulative|ceiling", str(lines))
    waiting = [(level, text) for level, text in _log if "waiting" in text.lower()]
    assert {level for level, _ in waiting} == {"DEBUG"}
    assert any("alive_by=os_descendant_busy" in text for _, text in waiting)


@pytest.mark.parametrize(
    ("alive_by", "children", "shown"),
    [
        (AliveBy.FRESH_PROGRESS, 2, "WAITING: subagents, quiet 15 min"),
        (AliveBy.OS_DESCENDANT_BUSY, 0, "WAITING: busy process, quiet 15 min"),
    ],
)
def test_a_long_wait_with_signs_of_work_is_not_called_stalled(
    tmp_path: Path, alive_by: AliveBy, children: int, shown: str
) -> None:
    wait = _Wait(
        tmp_path,
        alive_by=alive_by,
        children=children,
        policy=TimeoutPolicy(idle_timeout_seconds=300.0, max_session_seconds=None),
    )

    lines = wait.run(925)

    assert wait.watchdog.is_stalled
    assert shown in wait.status_bar()
    assert not re.search("stalled|stuck|frozen", " ".join(lines), re.IGNORECASE)


def test_a_subagent_that_waits_for_its_own_command_is_shown_as_waiting(tmp_path: Path) -> None:
    wait = _Wait(
        tmp_path,
        alive_by=AliveBy.CHILD_TASK_ALIVE,
        children=1,
        policy=TimeoutPolicy(idle_timeout_seconds=300.0, max_session_seconds=None),
    )

    lines = wait.run(925)

    assert wait.watchdog.is_stalled
    assert "WAITING: subagent's command, quiet 15 min" in wait.status_bar()
    assert "a subagent is waiting for its own command" in lines[-1]
    assert "so the limit is now" not in " ".join(lines)
    assert not re.search("stalled|stuck|frozen", " ".join(lines), re.IGNORECASE)


def test_a_long_wait_without_a_sign_of_work_is_called_stalled(tmp_path: Path) -> None:
    wait = _Wait(
        tmp_path,
        policy=TimeoutPolicy(
            idle_timeout_seconds=300.0, max_waiting_on_child_no_progress_seconds=900.0
        ),
    )
    wait.run(880)
    wait.corroboration = CorroborationSnapshot(
        alive_by=AliveBy.CPU_IDLE_WHILE_ALIVE, scoped_child_active=False
    )

    lines = wait.run(60)

    assert wait.verdict is WatchdogVerdict.WAITING_ON_CHILD
    assert "STALLED" in wait.status_bar()
    assert any("may be stuck" in line for line in lines)


def test_the_status_bar_drops_the_wait_when_the_lead_goes_on(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.run(700)
    assert "WAITING" in wait.status_bar()

    wait.watchdog.record_activity()
    wait.run(1)

    assert "WAITING" not in wait.status_bar()


def test_the_shorter_limit_of_a_stuck_job_is_the_one_shown(tmp_path: Path) -> None:
    lines = _Wait(tmp_path, alive_by=AliveBy.CPU_IDLE_WHILE_ALIVE, stuck_job_seconds=480.0).run(125)

    assert "(2 of 8 min used)" in lines[-1]


def test_a_run_that_ends_during_a_wait_leaves_no_wait_behind(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, alive_by=AliveBy.FRESH_PROGRESS, children=2, policy=_PRODUCTION)
    wait.run(700)
    assert "WAITING: subagents" in wait.status_bar()

    wait.watchdog.record_invocation_end()
    wait.collect()

    assert "WAITING" not in wait.status_bar()
    assert "is no longer waiting (it waited 11 min)" in wait.lines[-1][1]


@pytest.mark.parametrize("ended", [True, False])
def test_the_next_run_of_the_same_agent_is_called_stalled_when_it_hangs(
    tmp_path: Path, *, ended: bool
) -> None:
    wait = _Wait(tmp_path, alive_by=AliveBy.FRESH_PROGRESS, children=2, policy=_PRODUCTION)
    wait.run(700)
    if ended:
        wait.watchdog.record_invocation_end()
    wait.watchdog = wait.new_invocation()
    shown = len(wait.lines)

    wait.watchdog.set_stall_state(active=True, now=wait.clock.monotonic(), idle_elapsed=300.0)
    wait.collect()

    assert "STALLED" in wait.status_bar()
    assert "looks stalled: no activity for 5 min" in wait.lines[-1][1]
    assert len(wait.lines) > shown


def test_the_start_of_an_attempt_clears_what_an_unfinished_one_left(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.run(700)
    assert "WAITING" in wait.status_bar()

    wait.begin_attempt()

    assert "WAITING" not in wait.status_bar()


def test_a_stop_ends_the_wait_in_the_status_bar(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.run(2101)

    assert wait.verdict is WatchdogVerdict.FIRE
    assert not re.search("WAITING|STALLED", wait.status_bar())


def test_two_runs_of_the_same_agent_do_not_share_their_wait(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    first = wait.watchdog
    wait.run(430)
    second = wait.new_invocation()

    second.set_stall_state(active=True, now=wait.clock.monotonic(), idle_elapsed=300.0)
    wait.collect()
    assert "looks stalled" in wait.lines[-1][1]
    second.record_invocation_end()
    wait.collect()
    shown = len(wait.lines)
    wait.watchdog = first
    wait.run(100)
    assert len(wait.lines) == shown
    wait.run(20)

    assert len(wait.lines) == shown + 1
    assert "still waiting for its background work, last activity 9 min ago" in wait.lines[-1][1]


def test_an_open_step_is_named_only_while_no_other_work_is_known(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, alive_by=None)
    wait.corroboration = CorroborationSnapshot(only_a_step_is_open=True)

    assert "is waiting for the model or a tool call to finish" in wait.run(2)[0]
    assert "model or tool call open" in wait.status_bar()

    wait.corroboration = CorroborationSnapshot(
        only_a_step_is_open=True, alive_by=AliveBy.LOG_STALE_WHILE_ALIVE
    )
    assert "is still waiting for the model or a tool call to finish" in wait.run(150)[0]
    assert "model or tool call open" in wait.status_bar()

    wait.corroboration = CorroborationSnapshot(alive_by=AliveBy.OS_DESCENDANT_BUSY)
    assert "a process it started is using the CPU" in wait.run(150)[0]
    assert "tool call" not in wait.status_bar()


def test_an_open_command_is_still_background_work(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, alive_by=None)
    wait.corroboration = CorroborationSnapshot(only_a_step_is_open=True)
    wait.watchdog.record_mcp_tool_call(tool_name="exec")

    assert "background work" in wait.run(3)[0]


def test_an_open_call_of_another_tool_is_not_taken_for_the_model(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, alive_by=None)
    wait.corroboration = CorroborationSnapshot(only_a_step_is_open=True)
    wait.watchdog.record_mcp_tool_call(tool_name="visit_url")

    assert "is waiting for the model or a tool call to finish" in wait.run(3)[0]


def test_without_a_known_open_step_the_bar_says_that_nothing_works(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, alive_by=None)

    assert "is waiting for its background work" in wait.run(3)[0]
    wait.run(200)

    assert "no sign of work, quiet 3 min" in wait.status_bar()


def test_a_silent_process_that_ralph_knows_is_still_no_sign_of_work(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, alive_by=AliveBy.OS_DESCENDANT_ONLY_STALE_PROGRESS)

    assert "is waiting for its background work" in wait.run(3)[0]
    wait.run(200)

    assert "no sign of work, quiet 3 min" in wait.status_bar()


_AGY_REPORTS_AT = (57, 264, 270, 550, 780)
_SUBAGENTS_OF_AN_IDLE_LEAD = replace(_working_subagents(2.0), lead_call_is_open=False)


def _let_the_lead_answer_each_report(wait: _Wait) -> list[str]:
    bars = []
    now = 0
    for report_at in _AGY_REPORTS_AT:
        wait.run(report_at - now)
        bars.append(wait.status_bar())
        wait.watchdog.record_lifecycle_activity()
        wait.watchdog.record_activity()
        wait.collect()
        now = report_at
    return bars


def test_a_lead_that_only_answers_its_subagents_is_shown_as_waiting(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = _SUBAGENTS_OF_AN_IDLE_LEAD

    bars = _let_the_lead_answer_each_report(wait)

    assert "WAITING: subagents, active, 57 s so far" in bars[0]
    assert "WAITING: subagents, active, 4 min so far" in bars[1]
    assert "WAITING" not in bars[2]
    assert "WAITING: subagents, active, 9 min so far" in bars[3]
    assert "WAITING: subagents, active, 13 min so far" in bars[4]


def test_the_answers_of_a_waiting_lead_add_no_lines(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = _SUBAGENTS_OF_AN_IDLE_LEAD

    _let_the_lead_answer_each_report(wait)

    assert "is waiting for its background work" in wait.lines[0][1]
    assert not any("no longer waiting" in line for _, line in wait.lines)
    assert min(later - earlier for (earlier, _), (later, _) in pairwise(wait.lines)) >= 120


def test_the_shown_wait_uses_up_no_limit(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = _SUBAGENTS_OF_AN_IDLE_LEAD

    _let_the_lead_answer_each_report(wait)

    assert wait.verdict is WatchdogVerdict.CONTINUE
    assert wait.watchdog.cumulative_waiting_on_child_seconds == 0.0


def test_a_lead_that_works_itself_again_ends_the_wait_once(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = _SUBAGENTS_OF_AN_IDLE_LEAD
    wait.run(100)

    for _ in range(20):
        wait.watchdog.record_tool_use_activity()
        wait.run(10)
        assert "WAITING" not in wait.status_bar()

    _started, ended = wait.lines
    assert ended[1].endswith("is no longer waiting (it waited 100 s)")


@pytest.mark.parametrize("lead_call_is_open", [True, None])
def test_a_lead_that_may_run_a_tool_itself_is_not_called_waiting_early(
    tmp_path: Path, lead_call_is_open: bool | None
) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = replace(_working_subagents(2.0), lead_call_is_open=lead_call_is_open)

    assert wait.run(290) == []
    assert "WAITING" not in wait.status_bar()


def test_a_silent_lead_without_a_working_subagent_is_not_called_waiting_early(
    tmp_path: Path,
) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)

    assert wait.run(290) == []
    assert "WAITING" not in wait.status_bar()


def test_a_run_that_ends_between_two_answers_leaves_no_wait_behind(tmp_path: Path) -> None:
    wait = _Wait(tmp_path, policy=_PRODUCTION)
    wait.corroboration = _SUBAGENTS_OF_AN_IDLE_LEAD
    wait.run(180)
    wait.watchdog.record_activity()

    wait.watchdog.record_invocation_end()
    wait.collect()

    assert "is no longer waiting (it waited 3 min)" in wait.lines[-1][1]
    assert "WAITING" not in wait.status_bar()
