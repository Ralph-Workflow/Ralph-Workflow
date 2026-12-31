from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.timeout_clock import FakeClock
from ralph.display.parallel_display import ParallelDisplay
from ralph.git.conflict_stage_entries import ConflictStageEntries
from ralph.pipeline import build_integration_status
from ralph.pipeline.conflict_resolution import (
    ResolutionTerminationReason,
    emit_attempt_outcome,
    reset_driver_events_state,
    unfinished_round,
)
from ralph.pipeline.conflict_resolution.prompt import render_conflict_prompt
from ralph.pipeline.conflict_resolution.session import ResolutionSession
from ralph.pipeline.conflict_resolution.unfinished_round import UnfinishedRound
from ralph.pipeline.resolution_outcome import NextStrategyOutcome
from ralph.recovery.agent_unavailability_tracker import UnavailabilityEntry
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.events import FailureEventBus
from ralph.recovery.unavailability_reason import UnavailabilityReason

if TYPE_CHECKING:
    from pathlib import Path

_PHASE = "rebase_conflict_resolution"
_MARKED = "<<<<<<< HEAD\na\n=======\nb\n>>>>>>> x\n"


class _Lines(ParallelDisplay):
    def __init__(self) -> None:
        self.lines: list[str] = []

    def emit_warn_line(self, unit_id: str, tag: str, message: str) -> None:
        self.lines.append(message)


def _controller(*cooling: str) -> RecoveryController:
    controller = RecoveryController(
        options=RecoveryControllerOptions(
            cycle_cap=10,
            clock=FakeClock(start=0.0, epoch_start=1_767_225_600.0),
            event_bus=FailureEventBus(),
            unavailability_entries={
                agent: UnavailabilityEntry(
                    unavailable_until_ms=5_000,
                    reason=UnavailabilityReason.OUT_OF_CREDITS,
                    attempt=0,
                    base_backoff_ms=60_000,
                    max_backoff_ms=1_800_000,
                )
                for agent in cooling
            },
        ),
    )
    controller.register_phase_chain(_PHASE, ("first", "second"))
    return controller


def _feedback(root: Path, *unresolved: str, sides: tuple[int, ...] = (2, 3)) -> str:
    stages = {path: dict.fromkeys(sides, ("100644", "0" * 40)) for path in unresolved}
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(
            unfinished_round,
            "conflict_stage_entries",
            lambda _root, _paths: ConflictStageEntries(stages if sides else {}),
        )
        return _rendered_feedback(root, unresolved)


def _rendered_feedback(root: Path, unresolved: tuple[str, ...]) -> str:
    path = render_conflict_prompt(
        root=root,
        target="main",
        conflicted_paths=unresolved,
        round_index=2,
        round_cap=3,
        surviving_marker_paths=unresolved,
    )
    assert path is not None
    text = path.read_text(encoding="utf-8")
    return text[text.index("## Why this round exists") : text.index("## How to resolve")]


def _line(
    root: Path,
    *cooling: str,
    paths: tuple[str, ...] = ("a.py",),
    reason: ResolutionTerminationReason = ResolutionTerminationReason.RESOLUTION_INCOMPLETE,
    another_round: bool = True,
    seconds: float | None = 421.0,
) -> str:
    reset_driver_events_state()
    display = _Lines()
    session = ResolutionSession(recovery_controller=_controller(*cooling))
    session.initial_conflicted_count = 8
    session.unresolved_paths = paths
    session.terminal_reason = reason
    session.last_duration_seconds = seconds
    emit_attempt_outcome(
        display,
        NextStrategyOutcome(strategy=reason.value),
        session=session,
        round_=UnfinishedRound(root=root, index=1, cap=3, another_round=another_round),
    )
    assert len(display.lines) == 1
    return display.lines[0]


def test_a_deleted_file_is_not_said_to_contain_markers(tmp_path: Path) -> None:
    text = _feedback(tmp_path, "a.py")

    assert "- `a.py`" in text
    assert "deleted" in text
    assert "does not accept" in text
    assert "`:2:a.py`" in text
    assert "`:3:a.py`" in text
    assert "only so that the file exists" in text
    assert "marker" not in text
    assert "declar" not in text


def test_an_emptied_file_that_one_side_deleted_may_be_deleted(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("", encoding="utf-8")

    text = _feedback(tmp_path, "a.py", sides=(2,))

    assert "Delete them or keep the changed content" in text
    assert "`:2:a.py`" in text
    assert ":3:" not in text
    assert "Restore" not in text


def test_a_deleted_file_is_never_said_to_be_left_empty(tmp_path: Path) -> None:
    text = _feedback(tmp_path, "a.py", sides=(3,))

    assert "These files were deleted" in text
    assert "left them empty" not in text
    assert ":2:" not in text


def test_a_version_that_git_no_longer_has_is_not_named(tmp_path: Path) -> None:
    text = _feedback(tmp_path, "a.py", sides=())

    assert ":2:" not in text
    assert ":3:" not in text
    assert "read both sides from history" in text


def test_every_file_is_listed_under_its_own_reason(tmp_path: Path) -> None:
    (tmp_path / "marked.py").write_text(_MARKED, encoding="utf-8")
    (tmp_path / "empty.py").write_text("\n", encoding="utf-8")
    (tmp_path / "clean.py").write_text("a = 1\n", encoding="utf-8")

    text = _feedback(tmp_path, "gone.py", "marked.py", "empty.py", "clean.py")

    groups = [group for group in text.split("\n\n") if "- `" in group]
    assert [group.count("- `") for group in groups] == [1, 1, 1, 1]
    told = {group.split("`")[1]: text.split(group)[0].rsplit("\n\n", 2)[-2] for group in groups}
    assert "conflict markers" in told["marked.py"]
    assert "empty" in told["empty.py"]
    assert "deleted" in told["gone.py"]
    assert "git still lists" in told["clean.py"]
    assert "Every `<<<<<<<`, `=======` and `>>>>>>>` line must be gone" in text


def test_the_line_names_the_deletion_and_the_next_step(tmp_path: Path) -> None:
    line = _line(tmp_path, "first")

    assert line.startswith("RESOLUTION_INCOMPLETE: round 1 of 3 not accepted")
    assert "a.py was deleted, but both sides still have a version of it" in line
    assert "7 of 8 files resolved" in line
    assert "after 421 s" in line
    assert "next: round 2, second is ready now" in line
    for wrong in ("all ", "git add", "never", "none", "operator"):
        assert wrong not in line


def test_the_line_says_when_the_next_agent_is_ready(tmp_path: Path) -> None:
    line = _line(tmp_path, "first", "second")

    assert "next: round 2, first is available again at 2026-01-01T00:00:05+00:00" in line
    assert "ready now" not in line


def test_the_last_round_promises_no_further_round(tmp_path: Path) -> None:
    line = _line(tmp_path, another_round=False)

    assert "no round is left for this stop" in line
    assert "next: round" not in line


def test_another_ending_prints_only_what_was_measured(tmp_path: Path) -> None:
    line = _line(tmp_path, reason=ResolutionTerminationReason.ATTEMPT_FAILED, seconds=None)

    assert "ATTEMPT_FAILED" in line
    assert "duration" not in line
    assert "last_activity" not in line
    assert "git add" not in line


@pytest.mark.parametrize(
    ("until", "all_cooling"), [("now", False), ("2026-01-01T00:00:05+00:00", True)]
)
def test_all_agents_cool_down_only_when_none_is_ready(until: str, all_cooling: bool) -> None:
    status = build_integration_status(
        cause="RESOLUTION_INCOMPLETE",
        paths_with_reasons=(("a.py", "unresolved conflict"),),
        agents_can_finish=False,
        agent_reasons=("first: out_of_credits",),
        next_eligible_agent="second",
        until_when=until,
    )

    assert ("all 1 resolver agent is on cooldown" in status.summary) is all_cooling
    assert "first: out_of_credits" in status.summary
