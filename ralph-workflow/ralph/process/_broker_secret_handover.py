from __future__ import annotations

import os
from contextlib import contextmanager
from typing import TYPE_CHECKING

from ralph.agents._broker_secret_pipe import BROKER_PIPE_FD_ENV, BrokerSecretPipeError
from ralph.process._spawn_env import BROKER_SECRET_ENV

if TYPE_CHECKING:
    from collections.abc import Iterator, MutableMapping


@contextmanager
def broker_secret_pipe(child_env: MutableMapping[str, str]) -> Iterator[tuple[int, ...]]:
    secret = os.fsencode(child_env.pop(BROKER_SECRET_ENV, ""))
    if not secret:
        yield ()
        return
    read_fd, write_fd = os.pipe()
    try:
        try:
            os.set_blocking(write_fd, False)
            written = os.write(write_fd, secret)
        finally:
            os.close(write_fd)
        if written != len(secret):
            raise BrokerSecretPipeError(
                f"The broker secret is too long to hand to the MCP server: "
                f"{len(secret)} bytes, but only {written} fit in a pipe"
            )
        child_env[BROKER_PIPE_FD_ENV] = str(read_fd)
        yield (read_fd,)
    finally:
        os.close(read_fd)
