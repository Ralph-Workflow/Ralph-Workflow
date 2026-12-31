from __future__ import annotations

import ctypes
import os
import sys

import pytest

from tests._ralph_state_leak_guard import no_ralph_state_left_behind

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


@pytest.mark.skipif(sys.platform != "linux", reason="prctl exists only on Linux")
def test_a_test_that_makes_the_process_unreadable_is_reported_and_undone() -> None:
    libc = ctypes.CDLL(None)

    with (
        pytest.raises(pytest.fail.Exception, match="makes this process unreadable"),
        no_ralph_state_left_behind(),
    ):
        libc.prctl(4, 0, 0, 0, 0)

    assert libc.prctl(3, 0, 0, 0, 0) == 1


def test_a_variable_that_is_put_back_is_no_leak() -> None:
    with no_ralph_state_left_behind(), pytest.MonkeyPatch.context() as patched:
        patched.setenv(_NAME, "during the test")
