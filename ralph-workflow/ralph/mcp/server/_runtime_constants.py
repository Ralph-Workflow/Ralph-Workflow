from __future__ import annotations

from typing import Final, Literal

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_TRANSPORT: Literal["streamable-http"] = "streamable-http"
DEFAULT_MOUNT_PATH = "/mcp"
SERVER_POLL_INTERVAL_SECONDS = 0.01
SHUTDOWN_STACK_DUMP_DELAY_S: Final[float] = 3.0
