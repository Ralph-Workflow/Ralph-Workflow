from __future__ import annotations

import pytest

from ralph.pipeline import run_loop
from ralph.pipeline.cooldown_wait_context import CooldownWaitContext
from ralph.pipeline.state import AgentChainState, PipelineState, WaitReason
from ralph.recovery.controller import RecoveryController

_PHASE = "development"
_WAIT_MS = 5000


class _StopNowError(BaseException):
    pass


def _states() -> list[PipelineState]:
    retrying = PipelineState(
        phase=_PHASE,
        phase_chains={_PHASE: AgentChainState(agents=["claude"], current_index=0, retries=0)},
        last_retry_delay_ms=_WAIT_MS,
    )
    return [retrying, retrying.set_waiting(WaitReason.ALL_AGENTS_UNAVAILABLE, None)]


def _wait(state: PipelineState, error: BaseException) -> tuple[PipelineState, list[float]]:
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        raise error

    ctx = CooldownWaitContext(sleep=sleep, controller=RecoveryController())
    return run_loop.handle_cooldown_delay(state, ctx), sleeps


@pytest.mark.parametrize("state", _states(), ids=["one agent retries", "all agents wait"])
@pytest.mark.parametrize(
    "error",
    [SystemExit(143), KeyboardInterrupt(), GeneratorExit(), _StopNowError("over the limit")],
    ids=["exit", "ctrl-c", "generator exit", "own base exception"],
)
def test_a_request_to_exit_ends_the_wait(state: PipelineState, error: BaseException) -> None:
    with pytest.raises(type(error)) as raised:
        _wait(state, error)

    assert raised.value is error


@pytest.mark.parametrize("state", _states(), ids=["one agent retries", "all agents wait"])
@pytest.mark.parametrize("error", [OSError("no display"), RuntimeError("boom")])
def test_an_ordinary_error_is_retried_after_a_second(
    state: PipelineState, error: Exception
) -> None:
    after, sleeps = _wait(state, error)

    assert sleeps == [_WAIT_MS / 1000.0]
    assert after.last_retry_delay_ms == 1000
    assert after.phase == _PHASE
