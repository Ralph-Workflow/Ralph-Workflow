from __future__ import annotations

import io
import re
import struct
from typing import TYPE_CHECKING

import pytest
from rich.console import Console

from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.display.status_bar import StatusBarModel
from ralph.pipeline import runner
from ralph.pipeline.capture_progress import capture_progress
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.status_bar_authority import show_phase_status
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH
from ralph.workspace import FsWorkspace, WorkspaceScope

if TYPE_CHECKING:
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_start_and_the_end_of_both_sets_are_shown": "renamed to test_the_start_and_the_end_of_the_set_are_shown: Ralph Workflow takes only the pictures before development now, because nothing read the ones after it",
    "test_the_status_bar_names_no_agent_while_pictures_are_taken": "the second set, after the agent, is no longer taken",
    "test_a_display_that_cannot_print_costs_no_picture_and_no_run": "one set of 10 pictures is taken instead of two",
    "test_the_lines_can_be_printed_on_an_ascii_terminal": "one set is shown with two lines instead of two sets with four",
}

_PNG = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 375, 812) + b"0" * 9
_CAPTURE = 'echo x >> taken\ncat page.png > "$RALPH_CAPTURE_OUTPUT"\n'


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Display(ParallelDisplay):
    def __init__(self, root: Path) -> None:
        self.screen = _Tty()
        self.bars: list[tuple[str, str | None]] = []
        console = Console(file=self.screen, force_terminal=True, width=160)
        super().__init__(make_display_context(console=console, env={}), workspace_root=root)

    def update_status_bar(self, model: StatusBarModel) -> None:
        self.bars.append((model.phase_label, model.agent_name))

    def lines(self) -> list[str]:
        return re.findall(
            r"taking \d+ '\w+' pictures|\d+ of \d+ '\w+' pictures in \d+ s", self.screen.getvalue()
        )


@pytest.fixture
def display(tmp_path: Path) -> _Display:
    workspace = FsWorkspace(tmp_path)
    workspace.write(
        DESIGN_SYSTEM_POLICY_RELPATH,
        "# Design system\n\n"
        "RALPH-FACT: design_capture_command: sh capture.sh\n"
        "RALPH-FACT: design_target: /shop\n"
        "RALPH-FACT: viewports: 375x812, 1440x900\n"
        "RALPH-FACT: themes: light\n"
        "RALPH-FACT: states: default, empty, loading, error, overflow\n",
    )
    workspace.write("capture.sh", _CAPTURE)
    workspace.write(".agent/PLAN.md", "Restyle the shop")
    (tmp_path / "page.png").write_bytes(_PNG)
    return _Display(tmp_path)


def _develop(display: _Display, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RALPH_BROKER_SECRET", "secret")

    def agent(*_args: object, **_kwargs: object) -> object:
        display.bars.append(("the agent works", None))
        return runner.PipelineEvent.AGENT_SUCCESS

    monkeypatch.setattr(runner, "execute_effect_with_optional_display", agent)
    show_phase_status(
        display,
        StatusBarModel(
            workspace_root=str(root),
            phase_label="Development",
            phase_style="theme.phase.default",
            agent_name="the-last-agent",
        ),
    )
    display.bars.clear()
    runner.invoke_execute_effect_with_optional_display(
        InvokeAgentEffect(agent_name="dev", phase="development", prompt_file="prompt.md"),
        None,
        WorkspaceScope(root),
        display=display,
        verbosity=None,
        state=None,
        policy_bundle=None,
        pre_phase_role="execution",
        pre_phase_drain="development",
        run_id="a-run",
    )


def test_the_start_and_the_end_of_the_set_are_shown(
    display: _Display, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _develop(display, tmp_path, monkeypatch)

    lines = [re.sub(r"in \d+ s", "in N s", line) for line in display.lines()]
    assert lines == [
        "taking 10 'before' pictures",
        "10 of 10 'before' pictures in N s",
    ]


def test_the_status_bar_names_no_agent_while_pictures_are_taken(
    display: _Display, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _develop(display, tmp_path, monkeypatch)

    phase = ("Development", "the-last-agent")
    pictures = ("Taking Pictures", None)
    assert display.bars == [pictures, phase, ("the agent works", None)]


def test_a_failed_set_ends_with_the_number_that_was_taken(
    display: _Display, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "capture.sh").write_text(
        f'[ "$RALPH_CAPTURE_STATE" = loading ] && exit 3\n{_CAPTURE}'
    )

    _develop(display, tmp_path, monkeypatch)

    assert [line.partition(" in ")[0] for line in display.lines()] == [
        "taking 10 'before' pictures",
        "2 of 10 'before' pictures",
    ]
    assert display.bars[1] == ("Development", "the-last-agent")


@pytest.mark.parametrize("fault", [ValueError, OSError, RuntimeError])
def test_a_display_that_cannot_print_costs_no_picture_and_no_run(
    display: _Display,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: type[Exception],
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise fault("the terminal is gone")

    monkeypatch.setattr(display, "emit", broken)

    _develop(display, tmp_path, monkeypatch)

    assert (tmp_path / "taken").read_text().count("x") == 10
    assert ("the agent works", None) in display.bars


def test_the_lines_can_be_printed_on_an_ascii_terminal(
    display: _Display, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    said: list[str] = []
    monkeypatch.setattr(display, "emit", lambda _unit, line, **_kwargs: said.append(line))

    _develop(display, tmp_path, monkeypatch)

    assert len(said) == 2
    assert all(line.isascii() for line in said)


def test_a_set_that_ends_with_another_error_is_not_left_open() -> None:
    screen = _Tty()
    context = make_display_context(console=Console(file=screen, width=160), env={})

    with (
        pytest.raises(OSError, match="disk full"),
        capture_progress(ParallelDisplay(context), total=20),
    ):
        raise OSError("disk full")

    assert "taking the 'before' pictures ended with an error after 0 s" in screen.getvalue()


def test_a_set_stopped_with_ctrl_c_is_not_called_an_error() -> None:
    screen = _Tty()
    context = make_display_context(console=Console(file=screen, width=160), env={})

    with (
        pytest.raises(KeyboardInterrupt),
        capture_progress(ParallelDisplay(context), total=20),
    ):
        raise KeyboardInterrupt

    assert "taking the 'before' pictures stopped after 0 s" in screen.getvalue()
