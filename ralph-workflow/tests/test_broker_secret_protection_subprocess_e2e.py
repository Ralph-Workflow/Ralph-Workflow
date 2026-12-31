from __future__ import annotations

import sys

import pytest

from ralph.executor import run_process

pytestmark = [
    pytest.mark.subprocess_e2e,
    pytest.mark.timeout_seconds(20),
    pytest.mark.skipif(sys.platform != "linux", reason="prctl exists only on Linux"),
]

_PROGRAM = """
import ctypes
from ralph.mcp.server._process_secrecy import mint_and_protect_broker_secret

libc = ctypes.CDLL(None)
before = libc.prctl(3, 0, 0, 0, 0)
mint_and_protect_broker_secret()
print(before, libc.prctl(3, 0, 0, 0, 0))
"""


def test_minting_the_secret_really_makes_the_process_unreadable() -> None:
    result = run_process(sys.executable, ["-c", _PROGRAM])

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["1", "0"]
