from __future__ import annotations

import subprocess
import sys

import pytest
from loguru import logger

from ralph.process.manager import ProcessManager, ProcessTerminationIssuer, SpawnOptions


def _line_logged_when_stopped_by(issuer: ProcessTerminationIssuer) -> str:
    lines: list[str] = []
    manager = ProcessManager()
    child = manager.spawn(
        [sys.executable, "-c", "input()"],
        SpawnOptions(label="invoke:attempt:pi", stdin=subprocess.PIPE),
    )
    sink_id = logger.add(
        lambda message: lines.append(str(message)), level="INFO", format="{level}:{message}"
    )
    try:
        child.terminate(grace_period_s=0.0, issuer=issuer)
    finally:
        logger.remove(sink_id)
        manager.shutdown_all()
    (line,) = [entry for entry in lines if "KILLED" in entry]
    return line


@pytest.mark.parametrize(
    "issuer", [ProcessTerminationIssuer.INVOKE_TEARDOWN, ProcessTerminationIssuer.MCP_SHUTDOWN]
)
def test_a_routine_stop_is_not_blamed_on_the_operator(issuer: ProcessTerminationIssuer) -> None:
    line = _line_logged_when_stopped_by(issuer)

    assert line.startswith("INFO:")
    assert issuer.value in line
    assert "operator" not in line


def test_a_stop_by_the_operator_still_says_so() -> None:
    assert "operator_cancellation" in _line_logged_when_stopped_by(
        ProcessTerminationIssuer.OPERATOR
    )
