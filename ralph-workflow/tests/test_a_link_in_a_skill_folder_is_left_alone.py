from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from git import Repo
from loguru import logger

from ralph.cli.commands import run as run_module
from ralph.display.parallel_display import ParallelDisplay
from ralph.skills import get_skill_content, upstream
from ralph.skills.manager import SkillManager

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.timeout_seconds(5)

_NAME = "submit-artifact"
_OTHER = "submit-plan-artifact"
_THIRD = "submit-issues-artifact"
_FOURTH = "submit-fix-result-artifact"
_MARKER = ".ralph-managed.json"
_OLD_TEXT = "# an older text\n"


def _old_marker(name: str) -> str:
    return json.dumps(
        {
            "managed_by": "ralph-workflow",
            "skill": name,
            "installed_content_sha256": hashlib.sha256(_OLD_TEXT.encode()).hexdigest(),
        }
    )


@pytest.fixture
def warnings(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    told: list[str] = []
    sink = logger.add(
        lambda text: told.append(str(text)),
        level="WARNING",
        format="{message}",
        filter=lambda record: "submit-" in record["message"],
    )
    monkeypatch.setattr(
        ParallelDisplay,
        "emit_skill_failure_warning",
        lambda _self, failures: told.append(", ".join(failures)),
    )
    yield told
    logger.remove(sink)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warnings: list[str]) -> Path:
    for name, folder in (("HOME", "home"), ("XDG_CONFIG_HOME", "xdg"), ("XDG_CACHE_HOME", "cache")):
        monkeypatch.setenv(name, str(tmp_path / folder))
    monkeypatch.setattr(
        upstream,
        "maybe_update_universal_skills",
        lambda **_kwargs: upstream.UpdateOutcome(status="up-to-date"),
    )
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    _start(project)
    warnings.clear()
    return project


def _start(project: Path, *, forced: bool = False) -> None:
    if forced:
        SkillManager().reinstall_baseline_skills(workspace_root=project)
    else:
        run_module.sync_shipped_skills_on_pipeline_run(project)


def _main_root(project: Path) -> Path:
    return project / ".opencode" / "skills"


def _make_old(skill: Path) -> None:
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(_OLD_TEXT, encoding="utf-8")
    (skill / _MARKER).write_text(_old_marker(skill.name), encoding="utf-8")


def _text(skill: Path) -> str:
    return (skill / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("forced", [False, True])
@pytest.mark.parametrize("behind", ["outside", "project/own", None])
def test_nothing_behind_a_link_is_written(
    project: Path, tmp_path: Path, behind: str | None, forced: bool
) -> None:
    root = _main_root(project)
    target = tmp_path / (behind or "nowhere")
    linked = [_NAME, f"{_OTHER}/SKILL.md", f"{_THIRD}/{_MARKER}"]
    for name in (_NAME, _OTHER, _THIRD):
        _make_old(root / name)
    for number, path in enumerate(linked):
        target.mkdir(exist_ok=True)
        (root / path).rename(target / str(number))
        (root / path).symlink_to(target / str(number))
    if behind is None:
        shutil.rmtree(target)

    _start(project, forced=forced)

    assert all((root / path).is_symlink() for path in linked)
    assert _text(root / _FOURTH) == get_skill_content(_FOURTH)
    assert (root / _OTHER / _MARKER).read_text(encoding="utf-8") == _old_marker(_OTHER)
    assert _text(root / _THIRD) == _OLD_TEXT
    if behind is None:
        assert not target.exists()
    else:
        assert _text(root / _NAME) == _text(root / _OTHER) == _OLD_TEXT
        assert (target / "2").read_text(encoding="utf-8") == _old_marker(_THIRD)


@pytest.mark.parametrize(
    ("content", "forced"), [("mine", False), ('{"skills": []}', True), (None, False)]
)
def test_a_linked_list_of_skills_is_not_written(
    project: Path, tmp_path: Path, content: str | None, forced: bool
) -> None:
    behind, metadata = tmp_path / "behind", _main_root(project) / "metadata.json"
    if content is not None:
        behind.write_text(content, encoding="utf-8")
    metadata.unlink()
    metadata.symlink_to(behind)
    _make_old(metadata.parent / _NAME)

    _start(project, forced=forced)

    assert (behind.read_text(encoding="utf-8") if behind.exists() else None) == content
    assert _text(metadata.parent / _NAME) == get_skill_content(_NAME)


@pytest.mark.parametrize(
    ("real", "links", "forced"),
    [
        (".opencode/skills", [".claude/skills"], False),
        (".opencode/skills", [".claude/skills"], True),
        (".claude/skills", [".opencode/skills"], False),
        (".claude/skills", [".opencode/skills"], True),
        ("shared", [".opencode/skills", ".claude/skills", ".agents/skills"], False),
        ("shared", [".opencode/skills", ".claude/skills", ".agents/skills"], True),
        (".opencode", [".claude"], False),
    ],
)
def test_roots_that_are_the_same_folder_keep_their_skills(
    project: Path, real: str, links: list[str], forced: bool
) -> None:
    shutil.copytree(_main_root(project), project / "copy")
    for path in (real, *links):
        shutil.rmtree(project / path, ignore_errors=True)
    home_of_skills = project / real / ("skills" if real == ".opencode" else "")
    home_of_skills.parent.mkdir(exist_ok=True)
    (project / "copy").rename(home_of_skills)
    for link in links:
        (project / link).symlink_to(project / real, target_is_directory=True)
    _make_old(home_of_skills / _NAME)

    _start(project, forced=forced)
    _start(project, forced=forced)

    for name in (_NAME, _OTHER):
        assert not (home_of_skills / name).is_symlink()
        assert _text(_main_root(project) / name) == get_skill_content(name)


@pytest.mark.parametrize("forced", [False, True])
def test_skills_that_became_links_to_themselves_come_back(
    project: Path, warnings: list[str], forced: bool
) -> None:
    root = _main_root(project)
    shutil.rmtree(project / ".claude" / "skills")
    (project / ".claude" / "skills").symlink_to(root, target_is_directory=True)
    for name in (_NAME, _OTHER):
        shutil.rmtree(root / name)
        (root / name).symlink_to(name)

    _start(project, forced=forced)

    for name in (_NAME, _OTHER):
        assert _text(root / name) == get_skill_content(name)
    assert warnings == []


@pytest.mark.parametrize("forced", [False, True])
def test_a_main_skill_that_links_to_another_root_is_not_replaced_by_a_link_to_itself(
    project: Path, forced: bool
) -> None:
    main, second = _main_root(project) / _NAME, project / ".claude" / "skills" / _NAME
    shutil.rmtree(main)
    second.unlink()
    _make_old(second)
    main.symlink_to(second, target_is_directory=True)

    _start(project, forced=forced)

    assert not second.is_symlink()
    assert _text(main) == _OLD_TEXT


def test_a_linked_skill_is_named_once(project: Path, tmp_path: Path, warnings: list[str]) -> None:
    for root, name in ((".opencode", _NAME), (".claude", _OTHER)):
        skill = project / root / "skills" / name
        shutil.rmtree(skill) if not skill.is_symlink() else skill.unlink()
        (tmp_path / name).mkdir()
        (tmp_path / name / "SKILL.md").write_text("# mine\n", encoding="utf-8")
        skill.symlink_to(tmp_path / name)

    _start(project)
    _start(project)

    assert len(warnings) == 1
    assert f".opencode/skills/{_NAME}" in warnings[0]
    assert f".claude/skills/{_OTHER}" in warnings[0]


def test_a_conflict_without_a_link_is_still_reported(
    project: Path, tmp_path: Path, warnings: list[str]
) -> None:
    for root in (".claude", ".codex"):
        (project / root / "skills" / _NAME).unlink()
    (project / ".claude" / "skills" / _NAME).symlink_to(tmp_path / "nowhere")
    own = project / ".codex" / "skills" / _NAME
    own.mkdir()
    (own / "SKILL.md").write_text("# mine\n", encoding="utf-8")

    _start(project)

    assert f"sibling-conflict-{_NAME}" in warnings


def test_a_failed_replacement_keeps_the_old_skill(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill = _main_root(project) / _NAME
    _make_old(skill)
    real_replace = Path.replace

    def _fail_for_the_new_one(self: Path, target: Path) -> Path:
        if target == skill and "staging" in self.name:
            raise OSError("disk full")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _fail_for_the_new_one)
    _start(project)

    assert _text(skill) == _OLD_TEXT
    assert [path.name for path in skill.parent.iterdir() if path.name.startswith(".")] == []


def test_a_home_skill_lost_in_an_interrupted_replacement_comes_back(
    project: Path, tmp_path: Path
) -> None:
    SkillManager().reinstall_baseline_skills(workspace_root=project)
    skill = tmp_path / "home" / ".claude" / "skills" / _NAME
    skill.rename(skill.with_name(f".{_NAME}.ralph-backup"))

    _start(project)

    assert _text(skill) == get_skill_content(_NAME)
    assert not skill.with_name(f".{_NAME}.ralph-backup").exists()


def test_a_linked_home_folder_is_kept_up_to_date_without_touching_other_skills(
    project: Path, tmp_path: Path
) -> None:
    dotfiles, home = tmp_path / "dotfiles", tmp_path / "home"
    _make_old(dotfiles / _NAME)
    (dotfiles / "my-own").mkdir()
    (dotfiles / "my-own" / "SKILL.md").write_text("# mine\n", encoding="utf-8")
    for root in (".claude", ".agents"):
        (home / root).mkdir(parents=True)
        (home / root / "skills").symlink_to(dotfiles, target_is_directory=True)

    SkillManager().reinstall_baseline_skills(workspace_root=project)

    assert _text(dotfiles / _NAME) == get_skill_content(_NAME)
    assert _text(dotfiles / "my-own") == "# mine\n"
    assert not (dotfiles / _NAME).is_symlink()


@pytest.mark.subprocess_e2e
def test_the_skill_commit_takes_nothing_through_a_link(project: Path, tmp_path: Path) -> None:
    repo = Repo.init(project)
    with repo.config_writer() as config:
        config.set_value("user", "name", "Tester")
        config.set_value("user", "email", "tester@example.invalid")
    repo.git.add("--all")
    repo.git.commit("-m", "start")
    root = _main_root(project)
    _make_old(root / _NAME)
    repo.git.commit("-am", "an older skill")
    (root / _OTHER).rename(tmp_path / "behind")
    (root / _OTHER).symlink_to(tmp_path / "behind")
    shutil.rmtree(project / ".claude" / "skills")
    (project / ".claude" / "skills").symlink_to(root, target_is_directory=True)

    _start(project)

    changed = repo.git.show("--name-only", "--format=", "HEAD").split()
    repo.close()
    assert sorted(changed) == [
        f".opencode/skills/{_NAME}/{_MARKER}",
        f".opencode/skills/{_NAME}/SKILL.md",
    ]
