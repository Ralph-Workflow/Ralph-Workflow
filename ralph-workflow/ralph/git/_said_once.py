from __future__ import annotations

from collections import deque
from contextlib import suppress
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["stop_saying", "warn_once"]

_said: deque[tuple[str, Path, str]] = deque(maxlen=256)


def warn_once(topic: str, place: Path, message: str) -> None:
    entry = (topic, place, message)
    if entry not in tuple(_said):
        _said.append(entry)
        logger.warning("{}", message)


def stop_saying(topic: str, place: Path) -> None:
    for entry in tuple(_said):
        if entry[0] == topic and entry[1] == place:
            with suppress(ValueError):
                _said.remove(entry)
