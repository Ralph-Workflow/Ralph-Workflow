from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import OpenCodeExecutionStrategy
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import ProcessReaderCtx, read_lines_from_process
from ralph.agents.invoke.completion_quiesce import (
    CHILD_ACTIVITY_WINDOW_SECONDS,
    partial_child_edits,
    record_partial_child_edits,
)
from ralph.agents.invoke.opencode_subagent_sessions import OpenCodeChildPart
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.process.liveness import FakeLivenessProbe

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_LINE = '{"type":"text","sessionID":"ses_parent","part":{"type":"text","text":"Working."}}\n'
_FAR_AHEAD_MS = 9_000_000_000_000


class _Children:
    def __init__(self, *kinds: str) -> None:
        self._parts = [
            OpenCodeChildPart("ses_child", "fixer", "child", f"part-{at}", kind, _FAR_AHEAD_MS + at)
            for at, kind in enumerate(kinds)
        ]

    def fetch(self, _parent_session_id: str, _since_ms: int) -> list[OpenCodeChildPart]:
        return list(self._parts)

    def close(self) -> None:
        return


def _read_nothing(_size: int) -> str:
    return ""


class _Handle:
    stderr = SimpleNamespace(read=_read_nothing)
    pid = 999_997
    returncode = 0

    def __init__(self, declared: list[bool]) -> None:
        self.stdout = self._output(declared)

    def _output(self, declared: list[bool]) -> Iterator[str]:
        yield _LINE
        declared.append(True)

    def terminate(self, grace_period_s: float | None = None, **_kwargs: object) -> None:
        del grace_period_s

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return self.returncode

    def poll(self) -> int:
        return self.returncode


def _run_until_opencode_exits(root: Path, *child_parts: str) -> float:
    declared: list[bool] = []
    clock = FakeClock(start=0.0)
    lines = read_lines_from_process(
        _Handle(declared),
        ctx=ProcessReaderCtx(
            config=AgentConfig(cmd="opencode", transport=AgentTransport.OPENCODE),
            policy=TimeoutPolicy(idle_timeout_seconds=900.0, drain_window_seconds=0.0),
            execution_strategy=OpenCodeExecutionStrategy(label_scope=None, registry=None),
            liveness_probe=FakeLivenessProbe(active=False),
            opencode_child_part_source=_Children(*child_parts),
            expected_session_id="ses_parent",
            workspace_path=root,
            completion_is_terminal=lambda: bool(declared),
        ),
        _clock=clock,
    )
    assert [line.strip() for line in lines] == [_LINE.strip()]
    return clock.monotonic()


@pytest.mark.timeout_seconds(5)
def test_children_still_working_when_opencode_exits_are_reported_without_a_wait(
    tmp_path: Path,
) -> None:
    waited = _run_until_opencode_exits(tmp_path, "step-start", "tool:write")

    assert partial_child_edits(tmp_path) == ("ses_child",)
    assert waited < CHILD_ACTIVITY_WINDOW_SECONDS


@pytest.mark.timeout_seconds(5)
@pytest.mark.parametrize("child_parts", [(), ("step-start", "tool:write", "turn-end")])
def test_finished_children_are_not_reported_and_an_older_notice_is_removed(
    tmp_path: Path, child_parts: tuple[str, ...]
) -> None:
    record_partial_child_edits(tmp_path, agent="opencode", children=("ses_earlier",))

    _run_until_opencode_exits(tmp_path, *child_parts)

    assert partial_child_edits(tmp_path) == ()


@pytest.mark.timeout_seconds(5)
def test_a_child_that_was_given_more_work_is_reported(tmp_path: Path) -> None:
    _run_until_opencode_exits(tmp_path, "step-start", "turn-end", "step-start")

    assert partial_child_edits(tmp_path) == ("ses_child",)
