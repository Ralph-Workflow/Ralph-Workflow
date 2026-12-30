from __future__ import annotations

import threading
from collections import deque
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from types import TracebackType

__all__ = ["LogDisplayFaults"]

type _Place = tuple[str, int, type[BaseException]]

_reported: deque[_Place] = deque(maxlen=1024)
_REPORTED_LOCK = threading.RLock()


def _is_first_report(place: _Place) -> bool:
    with _REPORTED_LOCK:
        if place in _reported:
            return False
        _reported.append(place)
        return True


def _innermost(traceback: TracebackType) -> TracebackType:
    while traceback.tb_next is not None:
        traceback = traceback.tb_next
    return traceback


class LogDisplayFaults:
    __slots__ = ()

    def __enter__(self) -> None:
        return None

    def __exit__(
        self,
        kind: type[BaseException] | None,
        fault: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        if kind is None or traceback is None or not issubclass(kind, Exception):
            return False
        with suppress(Exception):
            code = traceback.tb_frame.f_code
            place = (code.co_filename, traceback.tb_lineno, kind)
            if _is_first_report(place):
                origin = _innermost(traceback)
                logger.warning(
                    "display fault in {} ({}:{}), raised at {}:{}: {!r}",
                    code.co_qualname,
                    Path(code.co_filename).name,
                    traceback.tb_lineno,
                    Path(origin.tb_frame.f_code.co_filename).name,
                    origin.tb_lineno,
                    fault,
                )
        return True
