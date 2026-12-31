from __future__ import annotations

import ctypes
from typing import Protocol, runtime_checkable

from ralph.checked_accessors import as_int


@runtime_checkable
class CFuncPtr(Protocol):
    argtypes: list[object]
    restype: object

    def __call__(self, *args: object, **kwargs: object) -> object: ...


def require_cfunc(value: object, *, symbol: str) -> CFuncPtr:
    if not isinstance(value, CFuncPtr):
        raise TypeError(f"MCP broker secret process protection failed: missing {symbol}")
    return value


def native_prctl(option: int, value: int) -> int:
    raw_prctl: object = getattr(ctypes.CDLL(None, use_errno=True), "prctl", None)
    prctl = require_cfunc(raw_prctl, symbol="prctl")
    return as_int(prctl(option, value), field="prctl result")


def protect_darwin_process() -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    raw_ptrace: object = getattr(libc, "ptrace", None)
    ptrace = require_cfunc(raw_ptrace, symbol="ptrace")
    raw_result = ptrace(31, 0, None, 0)
    if as_int(raw_result, field="ptrace result") != 0:
        raise RuntimeError("MCP broker secret process protection failed")
