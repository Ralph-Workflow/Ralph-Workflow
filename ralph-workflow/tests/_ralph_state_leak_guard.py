from __future__ import annotations

import ctypes
import os
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke import broker_secret_scope, parent_broker_secret
from ralph.mcp.server import process_protection

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_PREFIX = "RALPH_"
_PR_GET_DUMPABLE = 3
_PR_SET_DUMPABLE = 4


def _held_broker_secret() -> str | None:
    return parent_broker_secret(ambient=lambda _name: None)


def _ralph_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name.startswith(_PREFIX)}


def _process_is_unreadable() -> bool:
    return sys.platform == "linux" and ctypes.CDLL(None).prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0) == 0


@contextmanager
def no_ralph_state_left_behind(
    held_secret: Callable[[], str | None] = _held_broker_secret,
    is_unreadable: Callable[[], bool] = _process_is_unreadable,
) -> Iterator[None]:
    environment_before = _ralph_environment()
    secret_before = held_secret()
    unreadable_before = is_unreadable()
    yield
    environment_after = _ralph_environment()
    left = sorted(
        name
        for name in environment_before.keys() | environment_after.keys()
        if environment_before.get(name) != environment_after.get(name)
    )
    for name in left:
        os.environ.pop(name, None)
        if name in environment_before:
            os.environ[name] = environment_before[name]
    if held_secret() != secret_before:
        left.append("the held broker secret")
    if is_unreadable() and not unreadable_before:
        ctypes.CDLL(None).prctl(_PR_SET_DUMPABLE, 1, 0, 0, 0)
        left.append("the real protection that makes this process unreadable (prctl)")
    if left:
        pytest.fail(
            f"this test left changed Ralph Workflow state behind: {', '.join(left)}. "
            "Undo it in the test, for example with monkeypatch.setenv or broker_secret_scope. "
            "If a module fixture was first loaded during this test, look there too.",
            pytrace=False,
        )


@pytest.fixture(scope="session", autouse=True)
def _keep_the_test_process_readable() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(process_protection, "native_prctl", lambda _option, _value: 0)
        patched.setattr(process_protection, "protect_darwin_process", lambda: None)
        yield


@pytest.fixture(autouse=True)
def _fail_the_test_that_leaves_ralph_state_behind() -> Iterator[None]:
    with broker_secret_scope(), no_ralph_state_left_behind():
        yield
