from __future__ import annotations

import errno
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import psutil
import pytest

from ralph.agents.invoke.agent_scratch import SCRATCH_DIR_ENV, TempRootCensus, scratch_env
from ralph.agents.invoke.agent_scratch_reclaim import (
    reclaim_unused_scratch,
    record_scratch_claims,
    scratch_claims,
    settle_attempt_scratch,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_THREE_HOURS = 3 * 3600.0

RALPH_TEST_CHANGE_REASONS = {
    "test_the_scratch_dir_agents_are_given_is_reclaimed_once_unused": (
        "the age now also counts the change time, which os.utime cannot set back, so the test "
        "moves the clock forward instead; the expected result is unchanged"
    ),
}


@pytest.fixture(autouse=True)
def _no_other_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(psutil, "process_iter", lambda: [])


def _age(path: Path, seconds: float) -> None:
    moment = time.time() - seconds
    for current, directories, files in os.walk(path):
        for name in (*directories, *files):
            os.utime(Path(current) / name, (moment, moment))
        os.utime(current, (moment, moment))


def _roots(tmp_path: Path) -> tuple[Path, Path]:
    temp_root = (tmp_path / "tmp").resolve()
    workspace = (tmp_path / "workspace").resolve()
    temp_root.mkdir()
    workspace.mkdir()
    return temp_root, workspace


def test_a_temp_folder_the_attempt_created_and_named_is_claimed(tmp_path: Path) -> None:
    temp_root, workspace = _roots(tmp_path)
    (temp_root / "older-build").mkdir()
    census = TempRootCensus.take(roots=(temp_root,))
    (temp_root / "unitas-test-rs").mkdir()
    (temp_root / "unitas-test-rs2").mkdir()
    (temp_root / "someone-elses").mkdir()
    transcript = (
        f'{{"cmd":"CARGO_TARGET_DIR={temp_root}/unitas-test-rs cargo test\\n'
        f'ls {temp_root}/older-build"}}'
    )

    claimed = census.claimed_by(transcript, workspace)

    assert claimed == (temp_root / "unitas-test-rs",)


@pytest.mark.parametrize("fails_at", ["the start", "the end"])
def test_nothing_is_claimed_from_a_temp_root_that_could_not_be_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails_at: str
) -> None:
    temp_root, workspace = _roots(tmp_path)
    readable = tmp_path.resolve() / "readable"
    readable.mkdir()
    (temp_root / "older-build").mkdir()
    list_entries = Path.iterdir

    def too_many_open_files(path: Path) -> Iterator[Path]:
        if path == temp_root:
            raise OSError(errno.EMFILE, "Too many open files")
        return list_entries(path)

    if fails_at == "the start":
        monkeypatch.setattr(Path, "iterdir", too_many_open_files)
    census = TempRootCensus.take(roots=(temp_root, readable))
    (readable / "new-build").mkdir()
    monkeypatch.setattr(
        Path, "iterdir", list_entries if fails_at == "the start" else too_many_open_files
    )

    claimed = census.claimed_by(f"ls {temp_root}/older-build {readable}/new-build", workspace)

    assert claimed == (readable / "new-build",)


def test_ralphs_own_private_temp_dir_is_never_claimed(tmp_path: Path) -> None:
    temp_root, workspace = _roots(tmp_path)
    census = TempRootCensus.take(roots=(temp_root,))
    (temp_root / "raabcdefgh").mkdir()
    (temp_root / ".raabcdefgh.ralph-owner").write_text("1 2", encoding="utf-8")

    assert census.claimed_by(f"TMPDIR={temp_root}/raabcdefgh", workspace) == ()


@pytest.mark.skipif(sys.platform != "darwin", reason="needs directory birth times")
def test_only_a_target_dir_born_during_the_attempt_is_claimed(tmp_path: Path) -> None:
    temp_root, workspace = _roots(tmp_path)
    gate_target = workspace / "target" / "clippy"
    gate_target.mkdir(parents=True)
    _age(gate_target, 100)
    census = TempRootCensus.take(roots=(temp_root,), now=time.time() - 50)
    (workspace / "target" / "u1").mkdir()
    transcript = (
        '"cargo test --target-dir \\"target/u1\\"" '
        "`cargo clippy --target-dir target/clippy` --target-dir ."
    )

    assert census.claimed_by(transcript, workspace) == (workspace / "target" / "u1",)


def test_unused_claimed_scratch_is_reclaimed_and_live_scratch_is_kept(tmp_path: Path) -> None:
    temp_root, workspace = _roots(tmp_path)
    abandoned = temp_root / "u5probe"
    (abandoned / "debug").mkdir(parents=True)
    (abandoned / "debug" / "lib.rlib").write_text("x", encoding="utf-8")
    _age(abandoned, _THREE_HOURS)
    sibling_still_building = temp_root / "wtb-cargo-test"
    sibling_still_building.mkdir()
    _age(sibling_still_building, _THREE_HOURS)
    later = time.time() + _THREE_HOURS
    (sibling_still_building / "fresh.o").write_text("x", encoding="utf-8")
    os.utime(sibling_still_building / "fresh.o", (later, later))
    record_scratch_claims(workspace, (abandoned, sibling_still_building))

    removed = reclaim_unused_scratch(workspace, roots=(temp_root,), now=later)

    assert removed == 1
    assert not abandoned.exists()
    assert sibling_still_building.is_dir()
    assert scratch_claims(workspace) == (sibling_still_building,)


def test_a_claim_outside_the_workspace_and_temp_roots_is_dropped_untouched(
    tmp_path: Path,
) -> None:
    temp_root, workspace = _roots(tmp_path)
    elsewhere = tmp_path / "home-cache"
    elsewhere.mkdir()
    _age(elsewhere, _THREE_HOURS)
    record_scratch_claims(workspace, (elsewhere, workspace))

    assert reclaim_unused_scratch(workspace, roots=(temp_root,)) == 0
    assert elsewhere.is_dir()
    assert workspace.is_dir()
    assert scratch_claims(workspace) == ()


def test_the_scratch_dir_agents_are_given_is_reclaimed_once_unused(tmp_path: Path) -> None:
    temp_root, workspace = _roots(tmp_path)
    env = scratch_env(workspace)
    scratch = workspace / ".agent" / "scratch"
    assert env == {SCRATCH_DIR_ENV: str(scratch)}
    old_probe = scratch / "probe"
    old_probe.mkdir()
    _age(old_probe, _THREE_HOURS)
    current_log = scratch / "cargo.log"
    current_log.write_text("x", encoding="utf-8")
    later = time.time() + _THREE_HOURS
    os.utime(current_log, (later, later))

    assert reclaim_unused_scratch(workspace, roots=(temp_root,), now=later) == 1
    assert not old_probe.exists()
    assert current_log.exists()


def test_settling_an_attempt_records_what_it_left_behind(tmp_path: Path) -> None:
    temp_root, workspace = _roots(tmp_path)
    census = TempRootCensus.take(roots=(temp_root,))
    (temp_root / "diag_scripts").mkdir()

    claimed = settle_attempt_scratch(workspace, census, f"python {temp_root}/diag_scripts/a.py")

    assert claimed == (temp_root / "diag_scripts",)
    assert scratch_claims(workspace) == (temp_root / "diag_scripts",)


def test_a_claims_ledger_that_cannot_be_rewritten_does_not_fail_the_reclaim(
    tmp_path: Path,
) -> None:
    temp_root, workspace = _roots(tmp_path)
    vanished = temp_root / "already-gone"
    record_scratch_claims(workspace, (vanished,))
    agent_dir = workspace / ".agent"
    agent_dir.chmod(0o500)
    try:
        assert reclaim_unused_scratch(workspace, roots=(temp_root,)) == 0
    finally:
        agent_dir.chmod(0o700)
