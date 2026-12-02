from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.pipeline import auto_integrate_catchup as catchup
from ralph.pipeline import auto_integrate_remote_sync

if TYPE_CHECKING:
    from pathlib import Path

_INTERVAL_S = 30.0
_STALL_WINDOW_S = 300.0


@dataclass
class _Clock:
    current: float = 1000.0
    sleeps: list[float] = field(default_factory=list)

    def now(self) -> float:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.current += seconds


def _config() -> UnifiedConfig:
    return UnifiedConfig.model_validate(
        {
            "general": {
                "auto_integrate_enabled": True,
                "auto_integrate_target": "main",
                "auto_integrate_remote_enabled": False,
            }
        }
    )


def _run_ticks(tmp_path: Path, ticks: int) -> list[str]:
    clock = _Clock()
    remaining = iter(range(ticks))

    def wait(seconds: float) -> bool:
        if next(remaining, None) is None:
            return True
        clock.current += seconds
        return False

    worker = catchup.AutoIntegrateCatchupWorker(
        _config(),
        tmp_path,
        interval_seconds=_INTERVAL_S,
        tick=lambda: catchup.CATCHUP_UP_TO_DATE,
        wait=wait,
        clock=clock,
        stall_window_seconds=_STALL_WINDOW_S,
    )
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        worker.run()
    finally:
        logger.remove(sink_id)
    return [line for line in warnings if "publication" in line]


@pytest.fixture(autouse=True)
def _single_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    def lookup(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("no worktree listing in this test")

    monkeypatch.setattr(catchup, "resolve_integration_target", lambda *_a, **_k: "main")
    monkeypatch.setattr(catchup, "worktree_lookup", lookup)
    monkeypatch.setattr(catchup, "find_main_worktree_root", lambda root: root)
    monkeypatch.setattr(catchup, "try_acquire_lease", lambda *_a, **_k: object())
    monkeypatch.setattr(catchup, "end_agent_lease", lambda _lease: None)
    monkeypatch.setattr(
        auto_integrate_remote_sync, "reconcile_remote_publication", lambda *_a, **_k: None
    )


def test_a_session_taking_its_turn_on_the_shared_lease_logs_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pattern = [True, True, False] * 8
    turns = iter(pattern)
    monkeypatch.setattr(catchup, "is_lease_held", lambda *_a, **_k: next(turns, False))

    assert _run_ticks(tmp_path, len(pattern)) == []


def test_publication_held_off_past_the_stall_window_warns_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catchup, "is_lease_held", lambda *_a, **_k: True)

    warnings = _run_ticks(tmp_path, int(3 * _STALL_WINDOW_S / _INTERVAL_S))

    assert len(warnings) == 1
    assert "another mutation of this checkout holds its lease" in warnings[0]
