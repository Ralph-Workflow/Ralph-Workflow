from __future__ import annotations

import os

from ralph.agents._broker_secret import hold_broker_secret

BROKER_PIPE_FD_ENV = "RALPH_BROKER_SECRET_FD"
_READ_LIMIT_BYTES = 1024 * 1024


class BrokerSecretPipeError(OSError):
    pass


def receive_broker_secret() -> None:
    raw_fd = os.environ.pop(BROKER_PIPE_FD_ENV, None)
    if raw_fd is None:
        return
    try:
        read_fd = int(raw_fd)
        try:
            os.set_blocking(read_fd, False)
            secret = os.read(read_fd, _READ_LIMIT_BYTES)
        finally:
            os.close(read_fd)
    except (OSError, ValueError, OverflowError) as exc:
        raise BrokerSecretPipeError(
            f"The MCP server did not receive its broker secret: {exc}"
        ) from exc
    if not secret:
        raise BrokerSecretPipeError(
            "The MCP server did not receive its broker secret: the pipe was empty"
        )
    hold_broker_secret(os.fsdecode(secret))
