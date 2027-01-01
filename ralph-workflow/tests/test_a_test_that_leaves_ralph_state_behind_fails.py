from __future__ import annotations

import ctypes
import os
import signal
import sys
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke import broker_secret_scope
from ralph.cli import main as cli_main
from tests._ralph_state_leak_guard import no_ralph_state_left_behind

if TYPE_CHECKING:
    from types import FrameType

_NAME = "RALPH_LEAK_GUARD_PROBE"


def test_a_new_variable_is_named_without_its_value_and_removed() -> None:
    with pytest.raises(pytest.fail.Exception) as failure, no_ralph_state_left_behind():
        os.environ[_NAME] = "confidential"

    assert _NAME in str(failure.value)
    assert "confidential" not in str(failure.value)
    assert _NAME not in os.environ


@pytest.mark.parametrize("changed", ["other", None])
def test_a_changed_or_removed_variable_gets_its_value_back(
    monkeypatch: pytest.MonkeyPatch, changed: str | None
) -> None:
    monkeypatch.setenv(_NAME, "before")

    with pytest.raises(pytest.fail.Exception, match=_NAME), no_ralph_state_left_behind():
        if changed is None:
            del os.environ[_NAME]
        else:
            os.environ[_NAME] = changed

    assert os.environ[_NAME] == "before"


def test_a_broker_secret_that_stays_held_is_reported_without_its_value() -> None:
    held = iter([None, "confidential"])

    with (
        pytest.raises(pytest.fail.Exception, match="held broker secret") as failure,
        no_ralph_state_left_behind(lambda: next(held)),
    ):
        pass

    assert "confidential" not in str(failure.value)


def test_a_broker_secret_that_this_process_really_holds_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RALPH_BROKER_SECRET", "confidential")
    held = broker_secret_scope()

    with (
        pytest.raises(pytest.fail.Exception, match="held broker secret") as failure,
        no_ralph_state_left_behind(),
    ):
        held.__enter__()
    held.__exit__(None, None, None)

    assert "confidential" not in str(failure.value)


@pytest.mark.skipif(sys.platform != "linux", reason="prctl exists only on Linux")
def test_a_test_that_makes_the_process_unreadable_is_reported_and_undone() -> None:
    libc = ctypes.CDLL(None)

    with (
        pytest.raises(pytest.fail.Exception, match="makes this process unreadable"),
        no_ralph_state_left_behind(),
    ):
        libc.prctl(4, 0, 0, 0, 0)

    assert libc.prctl(3, 0, 0, 0, 0) == 1


def _another_handler(_signum: int, _frame: FrameType | None) -> None: ...


@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT", "SIGHUP", "SIGQUIT"])
def test_a_signal_handler_that_stays_is_named_and_put_back(name: str) -> None:
    signum = signal.Signals[name]
    before = signal.getsignal(signum)

    with (
        pytest.raises(pytest.fail.Exception, match=rf"{name} handler \(.*_another_handler\)"),
        no_ralph_state_left_behind(),
    ):
        signal.signal(signum, _another_handler)

    assert signal.getsignal(signum) == before


def test_the_terminal_handler_of_the_command_line_is_put_back_without_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(cli_main, "install_sanitizing_excepthook", lambda **_kwargs: None)
    cli_main.reset_cli_restore_state()

    with no_ralph_state_left_behind():
        cli_main.ensure_cli_terminal_restore(register_fn=lambda _hook: None)
        assert signal.getsignal(signal.SIGTERM) != before

    assert signal.getsignal(signal.SIGTERM) == before


def test_a_variable_that_is_put_back_is_no_leak() -> None:
    with no_ralph_state_left_behind(), pytest.MonkeyPatch.context() as patched:
        patched.setenv(_NAME, "during the test")
