from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.cli.commands import run as run_module
from ralph.skills.manager import SkillManager

if TYPE_CHECKING:
    from pathlib import Path

_HINT = "Ralph Workflow's skills in your home folder"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("RALPH_DISABLE_SKILL_UPDATES", "1")
    monkeypatch.setenv("COLUMNS", "400")
    return home


def _start(root: Path, capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    run_module.sync_shipped_skills_on_pipeline_run(root)
    return " ".join(capsys.readouterr().out.split())


def _version(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    monkeypatch.setattr("importlib.metadata.version", lambda _name: version)


def test_the_hint_names_the_folder_and_the_command(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    said = _start(tmp_path, capsys)

    assert f"{_HINT} ({home / '.claude' / 'skills'})" in said
    assert "--force-init-skills" in said
    assert "--diagnose" in said


def test_the_hint_comes_once_per_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _version(monkeypatch, "1.0")
    assert _HINT in _start(tmp_path, capsys)
    assert _HINT not in _start(tmp_path, capsys)

    _version(monkeypatch, "1.1")
    assert _HINT in _start(tmp_path, capsys)


def test_another_home_folder_gets_its_own_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _HINT in _start(tmp_path, capsys)

    monkeypatch.setenv("HOME", str(tmp_path / "other"))

    assert _HINT in _start(tmp_path, capsys)


def test_no_hint_once_the_command_has_updated_the_home_copies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    SkillManager().ensure_baseline_capabilities(workspace_root=tmp_path)

    assert _HINT not in _start(tmp_path, capsys)


def test_the_state_stays_visible_after_the_hint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _start(tmp_path, capsys)

    assert SkillManager().check_skills_for_updates() is True
