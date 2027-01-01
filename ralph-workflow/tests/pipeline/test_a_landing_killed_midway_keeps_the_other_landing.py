from __future__ import annotations

import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.git.rebase.rebase import rebase_onto
from ralph.pipeline import runner
from ralph.pipeline.effects import FanOutEffect
from ralph.pipeline.events import PipelineEvent, WorkerCompletedEvent
from ralph.pipeline.work_units import WorkUnit
from tests.scenarios._run_soak import WORK_FILE, AgentCall, SoakRun, git

if TYPE_CHECKING:
    from ralph.git.rebase.rebase import RebaseResult
    from ralph.pipeline.effects import Effect
    from ralph.pipeline.events import Event
    from ralph.pipeline.state import PipelineState

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]

_THEIRS = "theirs.txt"
_TEXT = "the whole text\nof the other landing\n"
_LONG_AGO = 4000
_INTERRUPTED = 130


class _KilledLanding:
    def __init__(self, soak: SoakRun, half_written: str | None) -> None:
        self.soak = soak
        self.half_written = half_written
        self.killed = False

    def rebase(self, target: str, *, repo_root: Path) -> RebaseResult:
        if self.killed:
            return rebase_onto(target, repo_root=repo_root)
        self.killed = True
        common = Path(
            git(self.soak.root, "rev-parse", "--path-format=absolute", "--git-common-dir")
        )
        attributes = common / "info" / "attributes"
        attributes.parent.mkdir(exist_ok=True)
        attributes.write_text(f"{_THEIRS} filter=stop\n", encoding="utf-8")
        git(self.soak.root, "config", "filter.stop.smudge", "kill -9 $PPID")
        rebase_onto(target, repo_root=repo_root)
        attributes.unlink()
        git(self.soak.root, "config", "--remove-section", "filter.stop")
        self._as_git_left_it()
        raise KeyboardInterrupt

    def _as_git_left_it(self) -> None:
        git_dir = Path(git(self.soak.root, "rev-parse", "--absolute-git-dir"))
        assert (git_dir / "rebase-merge").is_dir()
        assert not (self.soak.root / _THEIRS).exists()
        if self.half_written is not None:
            (self.soak.root / _THEIRS).write_text(self.half_written, encoding="utf-8")
        past = time.time() - _LONG_AGO
        for path in (git_dir / "rebase-merge", *git_dir.glob("*.lock")):
            os.utime(path, (past, past))


def _another_landing(soak: SoakRun, _call: AgentCall | None = None) -> bool:
    if not (soak.primary / _THEIRS).exists():
        soak.move_target(_THEIRS, _TEXT, "the other landing")
    return False


def _work_in_parallel(soak: SoakRun, monkeypatch: pytest.MonkeyPatch) -> None:
    determine = runner.call_determine_effect_from_policy

    async def work(**_: object) -> list[Event]:
        (soak.root / WORK_FILE).write_text("VALUE = 1\n", encoding="utf-8")
        git(soak.root, "commit", "-qam", "work of the workers")
        _another_landing(soak)
        return [
            PipelineEvent.FAN_OUT_STARTED,
            WorkerCompletedEvent(unit_id="one", exit_code=0),
            PipelineEvent.ALL_WORKERS_COMPLETE,
        ]

    def effect(state: PipelineState, *args: object, **options: object) -> Effect:
        if str(state.phase) != "development":
            return determine(state, *args, **options)
        unit = WorkUnit(unit_id="one", description="one", allowed_directories=["src"])
        return FanOutEffect(
            work_units=(unit,),
            max_workers=1,
            phase="development",
            run_post_fanout_verification=False,
        )

    monkeypatch.setattr("ralph.pipeline.parallel.coordinator.run_fan_out", work)
    monkeypatch.setattr(runner, "call_determine_effect_from_policy", effect)


@pytest.mark.parametrize("parallel", [False, True])
@pytest.mark.parametrize("half_written", [None, "the whole"])
def test_the_file_of_the_other_landing_stays_whole_on_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parallel: bool, half_written: str | None
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    if parallel:
        _work_in_parallel(soak, monkeypatch)
    else:
        soak.hooks["development_commit", 1] = _another_landing
    landing = _KilledLanding(soak, half_written)
    monkeypatch.setattr("ralph.pipeline.auto_integrate_rebase_merge.rebase_onto", landing.rebase)

    assert soak.run().exit_code == _INTERRUPTED
    assert landing.killed
    outcome = soak.resume()

    assert outcome.exit_code == 0, outcome.describe()
    assert f"{git(soak.primary, 'show', f'main:{_THEIRS}')}\n" == _TEXT
    assert git(soak.primary, "log", "--format=%s", "main", "--", _THEIRS) == "the other landing"
    assert git(soak.primary, "show", f"main:{WORK_FILE}") != "VALUE = 0"
    assert git(soak.root, "status", "--porcelain", "--", ".", ":!.agent") == ""
