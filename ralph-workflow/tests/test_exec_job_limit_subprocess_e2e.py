from __future__ import annotations

import sys
import time

import pytest

from ralph.mcp.tools import ExecJobRegistry, JobResult, JobSnapshot
from tests.test_exec_smoke_subprocess_e2e import _make_fast_liveness_config

pytestmark = [
    pytest.mark.subprocess_e2e,
    pytest.mark.required_auto_integrate_e2e,
    pytest.mark.timeout_seconds(15),
]

_CAPABILITY = "ProcessExecBounded"
_FIRST_LIMIT_S = 600
_SKIPPED_S = 590.0
_SCRIPTS = {
    "printing": "import time\nwhile True:\n    print('row', flush=True)\n    time.sleep(0.05)\n",
    "silent but busy": "while True:\n    pass\n",
    "hanging": "import time\ntime.sleep(60)\n",
}


class _SkippingClock:
    def __init__(self) -> None:
        self.skipped = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.skipped


@pytest.mark.parametrize(
    ("kind", "extended"), [("printing", True), ("silent but busy", True), ("hanging", False)]
)
def test_only_a_job_that_works_is_extended(kind: str, extended: bool) -> None:
    clock = _SkippingClock()
    registry = ExecJobRegistry(
        clock=clock,
        liveness_config=_make_fast_liveness_config(),
        sample_interval_s=0.05,
        auto_register_runtime_hooks=False,
    )
    job_id = registry.start(
        [sys.executable, "-c", _SCRIPTS[kind]],
        timeout_ms=3_600_000,
        max_runtime_ms=_FIRST_LIMIT_S * 1000,
        capability=_CAPABILITY,
    )
    try:
        assert isinstance(registry.wait(job_id, wait_ms=300, capability=_CAPABILITY), JobSnapshot)
        clock.skipped = _SKIPPED_S
        registry.wait(job_id, wait_ms=1300, capability=_CAPABILITY)

        said = registry.extend(job_id, max_runtime_ms=1_200_000, capability=_CAPABILITY)
        clock.skipped += 20.0
        outcome = registry.wait(job_id, wait_ms=700, capability=_CAPABILITY)

        assert said is not None
        assert said.startswith("Not extended") is not extended
        assert isinstance(outcome, JobSnapshot if extended else JobResult)
    finally:
        if registry.is_running(job_id):
            registry.cancel(job_id, capability=_CAPABILITY)
