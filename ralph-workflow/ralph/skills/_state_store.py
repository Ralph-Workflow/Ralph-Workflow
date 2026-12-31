from __future__ import annotations

import fcntl
import os
import time
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed
from ralph.skills._capability_state import CapabilityState

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from ralph.mcp.artifacts.file_backend import FileBackend

_CAPABILITIES_FILE_NAME = "ralph-workflow-capabilities.json"
_LOCK_WAIT_SECONDS: Final = 2.0
_LOCK_POLL_SECONDS: Final = 0.01
DEFAULT_STATE_PATH: Path = Path.home() / ".config" / _CAPABILITIES_FILE_NAME


def default_state_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / _CAPABILITIES_FILE_NAME
    return Path.home() / ".config" / _CAPABILITIES_FILE_NAME


def read_capability_state(path: Path | None = None) -> CapabilityState | None:
    resolved = path if path is not None else default_state_path()
    try:
        return CapabilityState.model_validate_json(resolved.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return CapabilityState()
    except (OSError, ValueError, ValidationError):
        return None


def load_capability_state(path: Path | None = None) -> CapabilityState:
    return read_capability_state(path) or CapabilityState()


def _wait_for_lock(descriptor: int) -> None:
    deadline = time.monotonic() + _LOCK_WAIT_SECONDS
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return
            Event().wait(_LOCK_POLL_SECONDS)
        else:
            return


@contextmanager
def _state_lock(state_file: Path) -> Iterator[None]:
    lock_file = state_file.with_name(f".{state_file.name}.lock")
    with ExitStack() as held:
        with suppress(OSError):
            state_file.parent.mkdir(parents=True, exist_ok=True)
            handle = held.enter_context(lock_file.open("a", encoding="utf-8"))
            _wait_for_lock(handle.fileno())
        yield


def update_capability_state(
    updates: Mapping[str, object], path: Path | None = None, *, replace_unreadable: bool = False
) -> CapabilityState:
    resolved = path if path is not None else default_state_path()
    with _state_lock(resolved):
        recorded = read_capability_state(resolved)
        updated = (recorded or CapabilityState()).model_copy(update=dict(updates))
        if recorded is not None or replace_unreadable:
            save_capability_state(updated, resolved)
    return updated


def save_capability_state(
    state: CapabilityState,
    path: Path | None = None,
    *,
    backend: FileBackend = DEFAULT_FILE_BACKEND,
) -> None:
    destination = (path if path is not None else default_state_path()).resolve()
    backend.mkdir(destination.parent, parents=True, exist_ok=True)
    atomic_write_text_if_changed(
        backend,
        destination,
        state.model_dump_json(indent=2),
        tmp_path=destination.with_name(f".{destination.name}.tmp"),
    )


__all__ = [
    "DEFAULT_STATE_PATH",
    "default_state_path",
    "load_capability_state",
    "read_capability_state",
    "save_capability_state",
    "update_capability_state",
]
