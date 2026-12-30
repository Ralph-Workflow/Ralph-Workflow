from __future__ import annotations

import os
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_BROKER_ENV_VAR_NAME = "RALPH_BROKER_SECRET"


class _HeldSecret:
    value: str | None = None


_held = _HeldSecret()


def parent_broker_secret(
    getenv: Callable[[str], str | None] | None = None,
    *,
    ambient: Callable[[str], str | None] = os.getenv,
) -> str | None:
    if getenv is not None:
        return getenv(_BROKER_ENV_VAR_NAME)
    return _held.value or ambient(_BROKER_ENV_VAR_NAME)


def hold_broker_secret(secret: str | None) -> None:
    _held.value = secret


@contextmanager
def broker_secret_scope() -> Iterator[None]:
    previous = _held.value
    inherited = os.environ.pop(_BROKER_ENV_VAR_NAME, None)
    if inherited:
        _held.value = inherited
    try:
        yield
    finally:
        _held.value = previous
        if inherited is not None:
            os.environ[_BROKER_ENV_VAR_NAME] = inherited
