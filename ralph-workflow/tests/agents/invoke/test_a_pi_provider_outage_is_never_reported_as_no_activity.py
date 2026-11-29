from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import strategy_for_transport
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    CompletionCheckOptions,
    PiProviderFailureExitError,
    check_process_result,
)
from ralph.config.enums import AgentTransport
from tests.fake_handle import _FakeHandle

if TYPE_CHECKING:
    from pathlib import Path

_UNAVAILABLE_UNTIL_RESET = (
    '503: {"message":"[kimi-coding/kimi-for-coding] Unavailable (reset after 29m 49s)",'
    '"retry_after":1789,"reset_at":"2026-11-29T10:23:25.000Z"}'
)
_PI_EXHAUSTED_ITS_RETRIES = [
    json.dumps(
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "content": [],
                "provider": "omnirouter",
                "model": "kmc/kimi-for-coding",
                "stopReason": "error",
                "errorMessage": _UNAVAILABLE_UNTIL_RESET,
            },
        }
    ),
    json.dumps(
        {
            "type": "auto_retry_end",
            "success": False,
            "attempt": 3,
            "finalError": _UNAVAILABLE_UNTIL_RESET,
        }
    ),
    json.dumps({"type": "agent_settled", "aborted": False}),
]


def test_a_completion_enforced_pi_run_that_hit_a_provider_outage_names_the_outage(
    tmp_path: Path,
) -> None:
    options = CompletionCheckOptions(
        execution_strategy=strategy_for_transport(AgentTransport.PI),
        workspace_path=tmp_path,
        policy=TimeoutPolicy(idle_timeout_seconds=None, parent_exit_grace_seconds=0.0),
    )

    with pytest.raises(PiProviderFailureExitError) as excinfo:
        check_process_result(_FakeHandle(returncode=0), "pi", _PI_EXHAUSTED_ITS_RETRIES, options)

    assert "Unavailable (reset after 29m 49s)" in excinfo.value.stderr


def test_a_pi_run_that_settled_after_its_provider_failed_names_the_outage_after_teardown(
    tmp_path: Path,
) -> None:
    options = CompletionCheckOptions(
        execution_strategy=strategy_for_transport(AgentTransport.PI),
        workspace_path=tmp_path,
        policy=TimeoutPolicy(idle_timeout_seconds=None, parent_exit_grace_seconds=0.0),
    )
    reaped_after_settling = _FakeHandle(returncode=-15, termination_issuer="invoke:process")

    with pytest.raises(PiProviderFailureExitError) as excinfo:
        check_process_result(reaped_after_settling, "pi", _PI_EXHAUSTED_ITS_RETRIES, options)

    assert "Unavailable (reset after 29m 49s)" in excinfo.value.stderr
