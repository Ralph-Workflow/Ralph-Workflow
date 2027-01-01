from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ralph.cli import main as cli
from ralph.cli.commands import run as run_command
from ralph.cli.commands.run import RunPipelineRequest, run_pipeline
from ralph.config.enums import Verbosity
from ralph.git import lock_recovery
from ralph.pipeline import checkpoint, one_run_per_folder
from ralph.pipeline.one_run_per_folder import EXIT_FOLDER_IN_USE, RUN_LOCK_NAME, only_run_in
from ralph.pipeline.state import PipelineState


@pytest.fixture
def folder(tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_git_repo)
    monkeypatch.setattr(one_run_per_folder, "WAIT_SECONDS", 0.0)
    return tmp_git_repo


def _everything_in(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_a_second_run_hears_who_works_in_the_folder(folder: Path) -> None:
    checkpoint.save(PipelineState(phase="development"), checkpoint.run_state_path(folder))
    said: list[str] = []

    with only_run_in(folder, said.append) as first, only_run_in(folder, said.append) as second:
        pass

    assert (first, second) == (True, False)
    message = said[-1]
    assert f"process {os.getpid()}, started 2" in message
    assert "last saved phase development" in message
    assert str(folder) in message
    assert "Only one run per folder" in message
    assert "may still be shutting down" in message
    assert "git worktree add" in message


def test_the_folder_is_free_again_when_a_run_ends(folder: Path) -> None:
    said: list[str] = []
    with pytest.raises(KeyboardInterrupt), only_run_in(folder, said.append):
        raise KeyboardInterrupt

    with only_run_in(folder, said.append) as free:
        assert free
    assert said == []


def test_a_stopped_run_keeps_the_folder_until_its_agents_are_gone(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    free_while_stopping: list[bool] = []

    def _stop_agents() -> None:
        with only_run_in(folder, lambda _: None) as free:
            free_while_stopping.append(free)

    def _interrupted(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(run_command, "load_config", _interrupted)
    monkeypatch.setattr(run_command, "handle_keyboard_interrupt_at_cli", _stop_agents)

    with pytest.raises(KeyboardInterrupt):
        run_pipeline(RunPipelineRequest())

    assert free_while_stopping == [False]
    with only_run_in(folder, pytest.fail) as free:
        assert free


def test_ctrl_c_stays_ctrl_c_when_stopping_the_agents_fails(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fails() -> None:
        raise RuntimeError("no such process")

    def _interrupted(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(run_command, "load_config", _interrupted)
    monkeypatch.setattr(run_command, "handle_keyboard_interrupt_at_cli", _fails)

    with pytest.raises(KeyboardInterrupt):
        run_pipeline(RunPipelineRequest())


def test_a_start_waits_for_a_run_that_is_just_ending(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(one_run_per_folder, "WAIT_SECONDS", 30.0)
    said: list[str] = []
    asked_to_end = threading.Event()
    working = threading.Event()

    def _ending_run() -> None:
        with only_run_in(folder, said.append):
            working.set()
            asked_to_end.wait(20)

    ending = threading.Thread(target=_ending_run)
    ending.start()
    assert working.wait(20)

    def _hear(text: str) -> None:
        said.append(text)
        asked_to_end.set()

    with only_run_in(folder, _hear) as free:
        assert free
    ending.join(20)
    assert len(said) == 1
    assert "Waiting up to 30 seconds" in said[0]


def test_a_folder_that_cannot_be_locked_gives_one_warning_and_starts(folder: Path) -> None:
    (folder / ".git" / RUN_LOCK_NAME).mkdir()
    said: list[str] = []

    with only_run_in(folder, said.append) as free:
        assert free

    assert len(said) == 1
    assert "Could not lock" in said[0]
    assert "starts anyway" in said[0]


def test_a_git_folder_that_cannot_be_read_gives_one_warning_and_starts(tmp_path: Path) -> None:
    (tmp_path / ".git").symlink_to(".git")
    said: list[str] = []

    with only_run_in(tmp_path, said.append) as free:
        assert free

    assert len(said) == 1
    assert "Could not lock" in said[0]


@pytest.mark.parametrize("place", ["worktrees/other", "modules/sub"])
def test_the_lock_is_never_taken_for_a_stale_git_lock(tmp_path: Path, place: str) -> None:
    git_dir = tmp_path / ".git" / place
    git_dir.mkdir(parents=True)
    (git_dir / RUN_LOCK_NAME).touch()
    (git_dir / "index.lock").touch()

    assert lock_recovery.git_lock_candidates(tmp_path / ".git") == [git_dir / "index.lock"]


@pytest.mark.parametrize("resume", [False, True])
def test_a_refused_start_changes_nothing(
    folder: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str], resume: bool
) -> None:
    (folder / "PROMPT.md").write_text("# Goal\n")
    (folder / "unfinished.py").write_text("half = 1\n")
    checkpoint.save(PipelineState(phase="development"), checkpoint.run_state_path(folder))
    with only_run_in(folder, pytest.fail):
        before = _everything_in(tmp_path)

        code = run_pipeline(RunPipelineRequest(resume=resume))

        assert _everything_in(tmp_path) == before
    assert code == EXIT_FOLDER_IN_USE
    assert str(os.getpid()) in capfd.readouterr().out


def test_a_refused_start_gives_its_reason_in_quiet_mode(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors: list[str] = []
    monkeypatch.setattr(run_command.logger, "error", errors.append)

    with only_run_in(folder, pytest.fail):
        code = run_pipeline(RunPipelineRequest(verbosity=Verbosity.QUIET))

    assert code == EXIT_FOLDER_IN_USE
    assert f"process {os.getpid()}" in errors[-1]


def test_a_parallel_worker_works_beside_its_own_run(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_command, "run_parallel_worker_from_manifest", lambda **_: 0)

    with only_run_in(folder, pytest.fail):
        code = run_pipeline(RunPipelineRequest(parallel_worker_manifest=folder / "worker.json"))

    assert code == 0


def test_a_commit_command_works_beside_a_run(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "handle_commit_plumbing", lambda *_, **__: 0)

    with only_run_in(folder, pytest.fail):
        result = CliRunner().invoke(cli.app, ["--generate-commit"])

    assert result.exit_code == 0


def test_an_integration_retry_does_not_run_beside_a_run(folder: Path) -> None:
    with only_run_in(folder, pytest.fail):
        before = _everything_in(folder)
        result = CliRunner().invoke(cli.app, ["--retry-integration"])
        assert _everything_in(folder) == before

    assert result.exit_code == EXIT_FOLDER_IN_USE
