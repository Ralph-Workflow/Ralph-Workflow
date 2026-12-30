from __future__ import annotations

import os
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke import broker_secret_scope, parent_broker_secret

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_PREFIX = "RALPH_"


def _held_broker_secret() -> str | None:
    return parent_broker_secret(ambient=lambda _name: None)


def _ralph_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name.startswith(_PREFIX)}


@contextmanager
def no_ralph_state_left_behind(
    held_secret: Callable[[], str | None] = _held_broker_secret,
) -> Iterator[None]:
    environment_before = _ralph_environment()
    secret_before = held_secret()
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
    if left:
        pytest.fail(
            f"this test left changed Ralph Workflow state behind: {', '.join(left)}. "
            "Undo it in the test, for example with monkeypatch.setenv or broker_secret_scope. "
            "If a module fixture was first loaded during this test, look there too.",
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def _fail_the_test_that_leaves_ralph_state_behind() -> Iterator[None]:
    with broker_secret_scope(), no_ralph_state_left_behind():
        yield
