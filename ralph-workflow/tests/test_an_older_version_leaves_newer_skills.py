from __future__ import annotations

import hashlib
import json
import shutil
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.cli.commands import run as run_module
from ralph.skills import get_skill_content, upstream
from ralph.skills.manager import SkillManager
from tests.test_pending_merge_commit_recovery import _git

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.timeout_seconds(5)

_NAME = "submit-artifact"
_OTHER_NAME = "submit-plan-artifact"
_MARKER = ".ralph-managed.json"
_OTHER_TEXT = "# another text\n"


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, folder in (("HOME", "home"), ("XDG_CONFIG_HOME", "xdg"), ("XDG_CACHE_HOME", "cache")):
        monkeypatch.setenv(name, str(tmp_path / folder))
    monkeypatch.setattr(
        upstream,
        "maybe_update_universal_skills",
        lambda **_kwargs: upstream.UpdateOutcome(status="up-to-date"),
    )


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="WARNING")
    yield lines
    logger.remove(sink)


@pytest.fixture
def skills(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    run_module.sync_shipped_skills_on_pipeline_run(project)
    (root,) = {path.resolve().parent for path in project.glob(f".*/skills/{_NAME}")}
    return root


def _start(tmp_path: Path) -> None:
    run_module.sync_shipped_skills_on_pipeline_run(tmp_path / "project")


def _written_by(
    root: Path, *, number: int | None, name: str = _NAME, text: str = _OTHER_TEXT
) -> Path:
    folder = root / name
    folder.mkdir(exist_ok=True)
    (folder / "SKILL.md").write_text(text, encoding="utf-8")
    marker: dict[str, str | int] = {
        "managed_by": "ralph-workflow",
        "skill": name,
        "installed_content_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }
    if number is not None:
        marker["text_number"] = number
    (folder / _MARKER).write_text(json.dumps(marker), encoding="utf-8")
    return folder


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(path): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _about_newer(lines: list[str]) -> list[str]:
    return [line for line in lines if "newer Ralph Workflow" in line]


def test_newer_skills_stay_and_one_line_names_the_way_out(
    tmp_path: Path, skills: Path, warnings: list[str]
) -> None:
    _written_by(skills, number=99)
    _written_by(skills, number=1, name="submit-from-the-future")
    (skills / "metadata.json").write_text('{"skills": ["submit-from-the-future"]}\n')
    shutil.rmtree(skills / _OTHER_NAME)
    before = _snapshot(skills)

    _start(tmp_path)

    after = _snapshot(skills)
    assert {path: after[path] for path in before} == before
    assert (skills / _OTHER_NAME / "SKILL.md").is_file()
    (line,) = _about_newer(warnings)
    assert "Update this version" in line
    assert "--force-init-skills" in line


@pytest.mark.parametrize("number", [None, 0])
def test_an_older_skill_is_replaced(tmp_path: Path, skills: Path, number: int | None) -> None:
    folder = _written_by(skills, number=number)

    _start(tmp_path)

    assert (folder / "SKILL.md").read_text(encoding="utf-8") == get_skill_content(_NAME)


def test_a_marker_without_a_number_is_not_rewritten_for_it(tmp_path: Path, skills: Path) -> None:
    _written_by(skills, number=None, text=get_skill_content(_NAME))
    before = _snapshot(skills)

    _start(tmp_path)

    assert _snapshot(skills) == before


def test_a_persons_edit_of_a_newer_skill_is_no_newer_skill(
    tmp_path: Path, skills: Path, warnings: list[str]
) -> None:
    folder = _written_by(skills, number=99)
    (folder / "SKILL.md").write_text("# mine\n", encoding="utf-8")

    _start(tmp_path)

    assert (folder / "SKILL.md").read_text(encoding="utf-8") == "# mine\n"
    assert _about_newer(warnings) == []


def test_force_replaces_newer_skills_but_no_edit(
    tmp_path: Path, skills: Path, monkeypatch: pytest.MonkeyPatch, warnings: list[str]
) -> None:
    newer = _written_by(skills, number=99)
    unknown = _written_by(skills, number=1, name="submit-from-the-future")
    edited = skills / _OTHER_NAME / "SKILL.md"
    edited.write_text("# mine\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path / "project")

    SkillManager().reinstall_baseline_skills(workspace_root=tmp_path / "project")
    _start(tmp_path)

    assert (newer / "SKILL.md").read_text(encoding="utf-8") == get_skill_content(_NAME)
    assert not unknown.exists()
    assert edited.read_text(encoding="utf-8") == "# mine\n"
    assert _about_newer(warnings) == []


def test_newer_home_skills_are_not_called_older(tmp_path: Path, warnings: list[str]) -> None:
    project = tmp_path / "project"
    project.mkdir()
    SkillManager().reinstall_baseline_skills(workspace_root=project)
    (root,) = {path.resolve().parent for path in (tmp_path / "home").glob(f"**/skills/{_NAME}")}
    folder = _written_by(root, number=99)

    assert SkillManager().outdated_skills_to_mention() is None
    SkillManager().ensure_baseline_capabilities(workspace_root=project)
    _start(tmp_path)

    assert (folder / "SKILL.md").read_text(encoding="utf-8") == _OTHER_TEXT
    assert len(_about_newer(warnings)) == 1


def test_a_newer_copy_beside_the_project_root_is_no_conflict(
    tmp_path: Path, skills: Path, warnings: list[str]
) -> None:
    link = next(
        path for path in (tmp_path / "project").glob(f".*/skills/{_NAME}") if path.is_symlink()
    )
    link.unlink()
    _written_by(link.parent, number=99)

    _start(tmp_path)

    assert (link / "SKILL.md").read_text(encoding="utf-8") == _OTHER_TEXT
    assert [line for line in warnings if "conflict" in line] == []


@pytest.mark.subprocess_e2e
def test_newer_skills_lead_to_no_commit(tmp_git_repo: Path) -> None:
    run_module.sync_shipped_skills_on_pipeline_run(tmp_git_repo)
    (root,) = {path.resolve().parent for path in tmp_git_repo.glob(f".*/skills/{_NAME}")}
    _written_by(root, number=99)
    _git(tmp_git_repo, "add", "-A")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "a newer version")
    before = _git(tmp_git_repo, "rev-parse", "HEAD").stdout

    run_module.sync_shipped_skills_on_pipeline_run(tmp_git_repo)

    assert _git(tmp_git_repo, "rev-parse", "HEAD").stdout == before
    assert _git(tmp_git_repo, "status", "--porcelain").stdout == ""
