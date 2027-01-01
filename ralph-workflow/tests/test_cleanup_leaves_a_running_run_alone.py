from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from ralph.cli.main import app
from ralph.pipeline.one_run_per_folder import EXIT_FOLDER_IN_USE, RUN_LOCK_NAME, only_run_in

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr("ralph.cli.commands.cleanup.find_repo_root", lambda: tmp_path)
    worker = tmp_path / ".agent" / "workers" / "unit-a"
    worker.mkdir(parents=True)
    (worker / "result.md").write_text("unfinished\n")
    return worker


def _cleanup(*arguments: str, answer: str | None = None) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["cleanup", *arguments], input=answer)
    return result.exit_code, " ".join(result.output.split())


@pytest.mark.parametrize(("arguments", "answer"), [(["--force"], None), ([], "y\n")])
def test_the_workers_of_a_running_run_stay(
    worker: Path, tmp_path: Path, arguments: list[str], answer: str | None
) -> None:
    with only_run_in(tmp_path, pytest.fail):
        exit_code, output = _cleanup(*arguments, answer=answer)

    assert exit_code == EXIT_FOLDER_IN_USE
    assert (worker / "result.md").read_text() == "unfinished\n"
    assert f"process {os.getpid()}" in output
    assert "Nothing was removed" in output


def test_the_workers_stay_when_nobody_can_tell_whether_a_run_is_working(
    worker: Path, tmp_path: Path
) -> None:
    (tmp_path / ".git" / RUN_LOCK_NAME).mkdir()

    exit_code, output = _cleanup("--force")

    assert exit_code == EXIT_FOLDER_IN_USE
    assert worker.is_dir()
    assert "Could not check" in output
    assert "Nothing was removed" in output


def test_the_list_is_shown_beside_a_running_run(worker: Path, tmp_path: Path) -> None:
    with only_run_in(tmp_path, pytest.fail):
        exit_code, output = _cleanup("--dry-run")

    assert exit_code == 0
    assert "unit-a" in output
    assert worker.is_dir()


def test_a_run_can_start_after_the_clean_up(worker: Path, tmp_path: Path) -> None:
    exit_code, _ = _cleanup("--force")

    assert exit_code == 0
    assert not worker.exists()
    with only_run_in(tmp_path, pytest.fail) as free:
        assert free
