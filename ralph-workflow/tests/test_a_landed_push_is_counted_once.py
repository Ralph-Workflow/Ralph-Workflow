from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.git.remote_push import PushResult, PushStatus
from ralph.pipeline.auto_integrate_remote_sync import (
    push_target_after_landing,
    reconcile_after_rejected_push,
)
from ralph.pipeline.auto_integrate_sync import REFRESH_REFRESHED
from ralph.pipeline.rebase_state import RebaseState
from ralph.pipeline.state import PipelineState

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.usefixtures("instant_push_retries")

_REPO = Path("/repo")
_LANDED = "a" * 40


class _Remote:
    def __init__(self, status: PushStatus) -> None:
        self._status = status

    def push_branch(
        self, repo_root: Path, target: str, *, remote: str, timeout_seconds: float
    ) -> PushResult:
        return PushResult(self._status, remote, target)

    def observe_remote_sha(self, repo_root: Path, target: str, *, remote: str) -> str | None:
        return "b" * 40

    def refresh_target(
        self, repo_root: Path, target: str, *, timeout_seconds: float, remote: str
    ) -> str:
        return REFRESH_REFRESHED


def _config() -> UnifiedConfig:
    return UnifiedConfig.model_validate(
        {"general": {"auto_integrate_remote_enabled": True, "auto_integrate_remote": "origin"}}
    )


def _record() -> RebaseState:
    return RebaseState(
        last_outcome="rebased",
        last_target="main",
        fast_forwarded=True,
        freshness_verdict="verified",
    )


def _push(status: PushStatus) -> RebaseState:
    return push_target_after_landing(
        _config(), _REPO, "main", _record(), remote_client=_Remote(status)
    )


def _reconcile(status: PushStatus) -> RebaseState:
    return reconcile_after_rejected_push(
        _config(), _REPO, "main", _record(), remote_client=_Remote(status)
    )


@pytest.fixture(autouse=True)
def _landed_target(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "ralph.pipeline.auto_integrate_remote_push.branch_sha", lambda _root, _target: _LANDED
    )


@pytest.mark.parametrize("push", [_push, _reconcile])
@pytest.mark.parametrize("status", [PushStatus.PUSHED, PushStatus.CREATED])
def test_a_push_that_lands_names_the_commit_and_is_counted(
    push: Callable[[PushStatus], RebaseState], status: PushStatus
) -> None:
    outcome = push(status)

    assert outcome.last_pushed_sha == _LANDED
    assert PipelineState(phase="development").copy_with(rebase=outcome).push_count == 1


@pytest.mark.parametrize("push", [_push, _reconcile])
def test_a_refused_push_is_not_counted(push: Callable[[PushStatus], RebaseState]) -> None:
    outcome = push(PushStatus.HOOK_REJECTED)

    assert outcome.last_pushed_sha is None
    assert PipelineState(phase="development").copy_with(rebase=outcome).push_count == 0


def test_a_record_that_is_stored_again_does_not_count_its_push_again() -> None:
    first = RebaseState(last_pushed_sha="1" * 40)
    state = PipelineState(phase="development").copy_with(rebase=first)

    state = state.copy_with(rebase=RebaseState())
    state = state.copy_with(rebase=first)
    assert state.push_count == 1

    state = state.copy_with(rebase=RebaseState(last_pushed_sha="2" * 40))
    assert state.push_count == 2


def test_the_count_survives_a_checkpoint() -> None:
    record = RebaseState(last_pushed_sha="1" * 40)
    state = PipelineState(phase="development").copy_with(rebase=record)

    restored = PipelineState.model_validate_json(state.model_dump_json())

    assert restored.copy_with(rebase=record).push_count == 1
