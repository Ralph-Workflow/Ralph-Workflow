from __future__ import annotations

import ctypes
import os
import signal
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.server import process_protection

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from types import FrameType

    _Handler = Callable[[int, FrameType | None], object] | int | None

_PREFIX = "RALPH_"
_PR_GET_DUMPABLE = 3
_PR_SET_DUMPABLE = 4
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT)
_HARMLESS_HANDLER = "ralph.cli.main.ensure_cli_terminal_restore."


def _held_broker_secret() -> str | None:
    from ralph.agents.invoke import parent_broker_secret

    return parent_broker_secret(ambient=lambda _name: None)


def _ralph_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name.startswith(_PREFIX)}


def _process_is_unreadable() -> bool:
    return sys.platform == "linux" and ctypes.CDLL(None).prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0) == 0


def _put_back_signal_handlers(before: Sequence[_Handler]) -> list[str]:
    left: list[str] = []
    for signum, earlier in zip(_STOP_SIGNALS, before, strict=True):
        now = signal.getsignal(signum)
        if now == earlier or earlier is None:
            continue
        signal.signal(signum, earlier)
        name = f"{getattr(now, '__module__', '')}.{getattr(now, '__qualname__', now)}"
        if not name.startswith(_HARMLESS_HANDLER):
            left.append(f"the {signum.name} handler ({name})")
    return left


@contextmanager
def no_ralph_state_left_behind(
    held_secret: Callable[[], str | None] = _held_broker_secret,
    is_unreadable: Callable[[], bool] = _process_is_unreadable,
) -> Iterator[None]:
    environment_before = _ralph_environment()
    secret_before = held_secret()
    unreadable_before = is_unreadable()
    handlers_before = [signal.getsignal(signum) for signum in _STOP_SIGNALS]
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
    left.extend(_put_back_signal_handlers(handlers_before))
    if left:
        pytest.fail(
            f"this test left changed Ralph Workflow state behind: {', '.join(left)}. "
            "Undo it in the test, for example with monkeypatch.setenv, broker_secret_scope or "
            "signal.signal. "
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
    from ralph.agents.invoke import broker_secret_scope

    with broker_secret_scope(), no_ralph_state_left_behind():
        yield
