from __future__ import annotations

import ast
import io
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from loguru import logger
from rich.console import Console

import ralph.display as display_package
from ralph.config.enums import Verbosity
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.display.phase_lifecycle import PhaseExitModel
from ralph.display.status_bar import StatusBar, StatusBarModel
from ralph.pipeline.phase_transition import emit_phase_transition_if_changed
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from tests._runner_phase_transition_banner_helper__stubdisplay import _StubDisplay

if TYPE_CHECKING:
    from collections.abc import Iterator

_POLICY = load_policy(Path(display_package.__file__).parents[1] / "policy" / "defaults").pipeline


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", format="{level} {message}")
    yield lines
    logger.remove(sink)


class _BrokenConsole(Console):
    def __init__(self, fault: BaseException) -> None:
        super().__init__(file=io.StringIO(), force_terminal=False, width=120, color_system=None)
        self.fault = fault

    def print(self, *_objects: object, **_options: object) -> None:
        raise self.fault


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def _display(console: Console) -> ParallelDisplay:
    return ParallelDisplay(make_display_context(console=console, env={}))


def _change_phase(display: object) -> str:
    return emit_phase_transition_if_changed(
        display,
        "planning",
        PipelineState(phase="planning_analysis", previous_phase="planning"),
        verbosity=Verbosity.VERBOSE,
        pipeline_policy=_POLICY,
    )


def test_a_fault_in_a_phase_change_surface_is_logged_and_the_others_still_run(
    warnings: list[str],
) -> None:
    class BannerError(Exception):
        pass

    class BrokenBanner(_StubDisplay):
        def emit_phase_close_banner(self, *_args: object, **_options: object) -> None:
            raise BannerError("no verdict")

    display = BrokenBanner()

    assert _change_phase(display) == "planning_analysis"

    assert display.transition_called == 1
    assert len(warnings) == 1
    assert "_emit_phase_change_surfaces (phase_transition.py:" in warnings[0]
    assert "BannerError('no verdict')" in warnings[0]


def test_a_fault_before_the_surfaces_never_stops_the_run(warnings: list[str]) -> None:
    class CounterError(Exception):
        pass

    class BrokenCounters(_StubDisplay):
        @property
        def last_phase_artifact_outcome(self) -> str | None:
            raise CounterError

    assert _change_phase(BrokenCounters()) == "planning_analysis"

    assert len(warnings) == 1
    assert "CounterError" in warnings[0]


def test_the_phase_close_banner_logs_each_kind_of_fault_once(warnings: list[str]) -> None:
    class FirstError(Exception):
        pass

    class SecondError(Exception):
        pass

    console = _BrokenConsole(FirstError("broken"))
    display = _display(console)
    exit_model = PhaseExitModel(phase_name="planning", phase_role="planning")

    for fault in (FirstError("broken"), FirstError("broken"), SecondError("broken")):
        console.fault = fault
        display.emit_phase_close_banner(exit_model)

    banner = "ParallelDisplay.emit_phase_close_banner (parallel_display.py:"
    lines = [line for line in warnings if banner in line]
    assert len(lines) == 2
    assert "FirstError('broken')" in lines[0]
    assert "SecondError('broken')" in lines[1]


def test_an_interrupt_is_not_a_display_fault() -> None:
    with pytest.raises(KeyboardInterrupt):
        _display(_BrokenConsole(KeyboardInterrupt())).emit_warning("stop")


def test_a_failing_log_sink_does_not_turn_a_display_fault_into_a_crash() -> None:
    class SurfaceError(Exception):
        pass

    reached: list[object] = []

    def failing_sink(line: object) -> None:
        reached.append(line)
        raise SurfaceError

    sink = logger.add(failing_sink, level="WARNING", catch=False)
    try:
        _display(_BrokenConsole(SurfaceError())).emit_warning("still running")
    finally:
        logger.remove(sink)

    assert reached


@pytest.mark.timeout_seconds(10)
def test_the_status_bar_releases_its_lock_before_it_logs() -> None:
    class RefreshError(Exception):
        pass

    def clock() -> float:
        if threading.current_thread().name == "ralph-status-bar":
            raise RefreshError
        return 1.0

    model = StatusBarModel(
        workspace_root="/w", phase_label="Planning", phase_style="", run_started_monotonic=0.0
    )
    bar = StatusBar(
        _display(Console(file=_Terminal(), force_terminal=True, width=120)), clock=clock
    )
    bar.update(model)
    updated: list[bool] = []
    logged = threading.Event()

    def update_from_another_thread(line: str) -> None:
        if "RefreshError" in line and not logged.is_set():
            other = threading.Thread(target=bar.update, args=(model,), daemon=True)
            other.start()
            other.join(timeout=1.0)
            updated.append(not other.is_alive())
            logged.set()

    sink = logger.add(update_from_another_thread, level="WARNING")
    try:
        bar.start()
        assert logged.wait(timeout=5.0)
    finally:
        bar.stop()
        logger.remove(sink)

    assert updated == [True]


def test_no_display_module_hides_every_fault() -> None:
    root = Path(display_package.__file__).parent
    hidden = [
        f"{path.name}:{node.lineno}"
        for path in sorted(root.rglob("*.py"))
        if path.name != "fault_log.py"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) in {"suppress", "contextlib.suppress"}
        and "Exception" in map(ast.unparse, node.args)
    ]

    assert hidden == []
