from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_bytes_if_changed

if TYPE_CHECKING:
    from ralph.mcp.websearch.secrets import EnvGetter

HOST_VENDOR_LOGIN_FILES: Final = (
    ".claude/.credentials.json",
    ".codex/auth.json",
    ".config/cursor/auth.json",
    ".cursor/auth.json",
)
_PRIVATE_FILE_MODE: Final = 0o600


@dataclass(frozen=True)
class HostLoginSnapshot:
    home: Path
    logins: tuple[tuple[str, bytes], ...]


def snapshot_host_logins(env_getter: EnvGetter = os.environ.get) -> HostLoginSnapshot | None:
    home_value = env_getter("HOME")
    if not home_value:
        return None
    home = Path(home_value)
    logins: list[tuple[str, bytes]] = []
    for relative in HOST_VENDOR_LOGIN_FILES:
        try:
            logins.append((relative, DEFAULT_FILE_BACKEND.read_bytes(home / relative)))
        except (KeyError, OSError):
            continue
    return HostLoginSnapshot(home=home, logins=tuple(logins))


def restore_deleted_host_logins(snapshot: HostLoginSnapshot | None, *, agent: str) -> list[str]:
    if snapshot is None:
        return []
    restored: list[str] = []
    for relative, payload in snapshot.logins:
        path = snapshot.home / relative
        if DEFAULT_FILE_BACKEND.exists(path):
            continue
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_bytes_if_changed(DEFAULT_FILE_BACKEND, path, payload)
            path.chmod(_PRIVATE_FILE_MODE)
        except OSError as exc:
            logger.error(
                "agent {} deleted the host's vendor login {} and it could not be restored: {}",
                agent,
                path,
                exc,
            )
            continue
        logger.error(
            "agent {} deleted the host's vendor login {}; restored it. Agent work must "
            "never remove the operator's own sign-ins (run vendor credential imports "
            "against a scratch HOME instead)",
            agent,
            path,
        )
        restored.append(relative)
    return restored


__all__ = [
    "HOST_VENDOR_LOGIN_FILES",
    "HostLoginSnapshot",
    "restore_deleted_host_logins",
    "snapshot_host_logins",
]
