from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


def register_session_end_hook(hook: Callable[[], None]) -> None:
    runtime = importlib.import_module("ralph.mcp.server.runtime")
    for name in ("register_shutdown_hook", "register_owner_loss_hook"):
        register: object = getattr(runtime, name)
        if not callable(register):
            raise TypeError(f"{name} is not a hook registrar callable")
        register(hook)


__all__ = ["register_session_end_hook"]
