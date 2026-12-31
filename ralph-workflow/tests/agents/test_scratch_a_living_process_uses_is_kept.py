from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from ralph.agents.invoke.agent_scratch import SCRATCH_DIR_ENV, scratch_dir
from ralph.agents.invoke.agent_scratch_reclaim import (
    reclaim_unused_scratch,
    record_scratch_claims,
)

_THREE_HOURS = 3 * 3600.0


@dataclass
class _Process:
    directory: Path | None = Path("/")
    arguments: tuple[str, ...] = ()
    environment: dict[str, str] | None = field(default_factory=dict)
    opened: tuple[Path, ...] = ()
    program: Path = Path("/usr/bin/sh")

    def cwd(self) -> str:
        if self.directory is None:
            raise psutil.AccessDenied(1)
        return str(self.directory)

    def cmdline(self) -> list[str]:
        return list(self.arguments)

    def environ(self) -> dict[str, str]:
        if self.environment is None:
            raise psutil.AccessDenied(1)
        return self.environment

    def open_files(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(path=str(path)) for path in self.opened]

    def exe(self) -> str:
        return str(self.program)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    return root


def _folder(workspace: Path, name: str) -> Path:
    folder = scratch_dir(workspace) / name
    folder.mkdir(parents=True)
    (folder / "data.bin").write_text("x", encoding="utf-8")
    return folder


def _kept_beside(
    process: _Process, monkeypatch: pytest.MonkeyPatch, workspace: Path, *names: str
) -> set[str]:
    folders = [_folder(workspace, name) for name in names]
    monkeypatch.setattr(psutil, "process_iter", lambda: [process])
    _reclaim_later(workspace)
    return {folder.name for folder in folders if folder.exists()}


def _reclaim_later(workspace: Path, *roots: Path) -> int:
    return reclaim_unused_scratch(workspace, roots=roots, now=time.time() + _THREE_HOURS)


def _agents_environment(workspace: Path) -> dict[str, str]:
    return {SCRATCH_DIR_ENV: str(scratch_dir(workspace))}


def test_a_working_directory_an_open_file_and_a_program_keep_their_folder(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = scratch_dir(workspace)
    process = _Process(
        directory=scratch / "cwd",
        opened=(scratch / "opened" / "data.bin",),
        program=scratch / "program" / "bin" / "tool",
    )

    kept = _kept_beside(process, monkeypatch, workspace, "cwd", "opened", "program", "unused")

    assert kept == {"cwd", "opened", "program"}


def test_a_full_path_counts_for_every_process(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = _Process(
        arguments=("sh", "-c", f"while :; do cat {scratch_dir(workspace)}/cache/f; done")
    )

    assert _kept_beside(process, monkeypatch, workspace, "cache", "cache-2") == {"cache"}


def test_relative_arguments_are_read_from_the_working_directory(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = _Process(
        directory=scratch_dir(workspace) / "cwd",
        arguments=("tool", "../sibling/data.bin", "--out=../option"),
    )

    kept = _kept_beside(process, monkeypatch, workspace, "cwd", "sibling", "option", "unused")

    assert kept == {"cwd", "sibling", "option"}


@pytest.mark.parametrize(
    "script",
    [
        "while :; do cat $RALPH_SCRATCH_DIR/cache/f; sleep 9; done",
        'cat "${RALPH_SCRATCH_DIR}/cache/f"; sleep 9',
        "cd $RALPH_SCRATCH_DIR && while :; do cat cache/f; sleep 9; done",
    ],
)
def test_a_shell_script_that_names_the_folder_through_the_variable_keeps_it(
    script: str, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = _Process(
        directory=workspace,
        arguments=("sh", "-c", script),
        environment=_agents_environment(workspace),
    )

    assert _kept_beside(process, monkeypatch, workspace, "cache", "cache-2") == {"cache"}


@pytest.mark.parametrize("directory", [Path("/"), None])
def test_a_process_with_the_agents_environment_counts_wherever_it_runs(
    directory: Path | None, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = _Process(
        directory=directory,
        arguments=("sh", "-c", "sleep 9; cat $RALPH_SCRATCH_DIR/cache/f"),
        environment=None if directory is None else _agents_environment(workspace),
    )

    assert _kept_beside(process, monkeypatch, workspace, "cache", "unused") == {"cache"}


@pytest.mark.parametrize(
    "script",
    [
        "for name in $RALPH_SCRATCH_DIR/*/f; do cat $name; done",
        "sleep 9; cat $RALPH_SCRATCH_DIR/$name/f",
        "sleep 9; cat .agent/scratch/ca*/f",
    ],
)
def test_a_name_that_only_the_shell_knows_keeps_everything(
    script: str, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = _Process(
        directory=workspace,
        arguments=("sh", "-c", script),
        environment=_agents_environment(workspace),
    )

    assert _kept_beside(process, monkeypatch, workspace, "cache", "other") == {"cache", "other"}


@pytest.mark.parametrize(
    ("arguments", "environment"),
    [
        (("cargo", "build", "--target-dir", "/elsewhere/target/x"), {}),
        (
            ("sh", "-c", "cat $RALPH_SCRATCH_DIR/target/f"),
            {SCRATCH_DIR_ENV: "/elsewhere/.agent/scratch"},
        ),
    ],
)
def test_the_same_name_in_another_place_keeps_nothing(
    arguments: tuple[str, ...],
    environment: dict[str, str],
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _Process(directory=Path("/elsewhere"), arguments=arguments, environment=environment)

    assert _kept_beside(process, monkeypatch, workspace, "target") == set()


def test_a_temp_folder_an_attempt_left_behind_is_kept_while_it_is_used(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temp_root = tmp_path / "temp"
    used, unused = temp_root / "build", temp_root / "old"
    used.mkdir(parents=True)
    unused.mkdir()
    record_scratch_claims(workspace, (used, unused))
    monkeypatch.setattr(psutil, "process_iter", lambda: [_Process(directory=used)])

    assert _reclaim_later(workspace, temp_root) == 1
    assert used.is_dir()
    assert not unused.exists()

    monkeypatch.setattr(psutil, "process_iter", lambda: [])

    assert _reclaim_later(workspace, temp_root) == 1
    assert not used.exists()


def test_nothing_is_deleted_when_the_processes_cannot_be_listed(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(workspace, "unknown")

    def _refuse() -> list[psutil.Process]:
        raise PermissionError("no process table")

    monkeypatch.setattr(psutil, "process_iter", _refuse)

    assert _reclaim_later(workspace) == 0
    assert folder.is_dir()


def test_a_process_that_starts_during_the_clean_up_keeps_its_folder(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _folder(workspace, "a-first"), _folder(workspace, "b-second")

    def _started_after_the_first_deletion() -> list[_Process]:
        return [] if first.exists() else [_Process(directory=second)]

    monkeypatch.setattr(psutil, "process_iter", _started_after_the_first_deletion)

    assert _reclaim_later(workspace) == 1
    assert not first.exists()
    assert (second / "data.bin").exists()


def test_a_mount_that_appears_during_the_process_check_is_not_emptied(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(workspace, "mounted")
    mounts: list[SimpleNamespace] = []

    def _mounted_meanwhile() -> list[_Process]:
        mounts.append(SimpleNamespace(mountpoint=str(folder.resolve() / "source")))
        return []

    monkeypatch.setattr(psutil, "process_iter", _mounted_meanwhile)
    monkeypatch.setattr(psutil, "disk_partitions", lambda *, all: list(mounts))

    assert _reclaim_later(workspace) == 0
    assert (folder / "data.bin").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX process inspection")
@pytest.mark.subprocess_e2e
def test_a_real_shell_loop_keeps_the_folder_it_reads(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    used, unused = _folder(workspace, "loop"), _folder(workspace, "free")
    process = subprocess.Popen(
        ["sh", "-c", "read _; cat $RALPH_SCRATCH_DIR/loop/data.bin"],
        cwd="/",
        env={**os.environ, **_agents_environment(workspace)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    every_process = psutil.process_iter
    monkeypatch.setattr(
        psutil,
        "process_iter",
        lambda: [found for found in every_process() if found.pid == process.pid],
    )
    try:
        removed = _reclaim_later(workspace)
    finally:
        output, _ = process.communicate(b"\n", timeout=10)

    assert removed == 1
    assert used.is_dir()
    assert not unused.exists()
    assert output == b"x"
