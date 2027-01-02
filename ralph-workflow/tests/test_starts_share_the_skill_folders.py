from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.cli.commands import run as run_module
from ralph.skills import get_skill_content, upstream
from ralph.skills.gating import UNIVERSAL_SKILL_UPDATE_DISABLE_ENV
from ralph.skills.manager import SkillManager

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.timeout_seconds(20)

_NAME = "submit-artifact"
_OTHER = "submit-plan-artifact"
_STAGED = f"{upstream.STAGING_PREFIX}some-skill-0123"
_HOLD = (
    "import fcntl, sys, time\n"
    "held = open(sys.argv[1], 'a')\n"
    "fcntl.flock(held, fcntl.LOCK_EX)\n"
    "print('held', flush=True)\n"
    "time.sleep(60)\n"
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, folder in (("HOME", "home"), ("XDG_CONFIG_HOME", "xdg"), ("XDG_CACHE_HOME", "cache")):
        monkeypatch.setenv(name, str(tmp_path / folder))
    monkeypatch.setenv(UNIVERSAL_SKILL_UPDATE_DISABLE_ENV, "1")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    SkillManager().reinstall_baseline_skills(workspace_root=project)
    return project


def _home_skills(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".claude" / "skills"


def _staged(root: Path) -> Path:
    staged = root / _STAGED
    staged.mkdir()
    (staged / "SKILL.md").write_text("# new\n", encoding="utf-8")
    return staged


@contextmanager
def _held(path: Path) -> Iterator[None]:
    descriptor = os.open(path, os.O_RDONLY if path.is_dir() else os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    try:
        yield
    finally:
        os.close(descriptor)


def _process(project: Path, code: str, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", code, *args], cwd=project, stdout=subprocess.PIPE, text=True
    )


def _start(project: Path) -> None:
    run_module.sync_shipped_skills_on_pipeline_run(project)


def _text(skill: Path) -> str:
    return (skill / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.subprocess_e2e
def test_a_start_clears_up_only_after_the_other_process_is_gone(
    project: Path, tmp_path: Path
) -> None:
    staged = _staged(_home_skills(tmp_path))
    holder = _process(project, _HOLD, str(upstream.publication_lock_path()))
    assert holder.stdout is not None
    assert holder.stdout.readline() == "held\n"
    _start(project)
    assert _text(staged) == "# new\n"

    holder.send_signal(signal.SIGKILL)
    holder.communicate(timeout=5)
    _start(project)

    assert not staged.exists()


def test_two_starts_at_once_leave_every_skill_whole(project: Path, tmp_path: Path) -> None:
    root = project / ".opencode" / "skills"
    for name in (_NAME, _OTHER):
        shutil.rmtree(root / name)

    starts = [threading.Thread(target=_start, args=(project,)) for _ in range(2)]
    for started in starts:
        started.start()
    for started in starts:
        started.join(timeout=10)

    assert [_text(root / name) for name in (_NAME, _OTHER)] == [
        get_skill_content(name) for name in (_NAME, _OTHER)
    ]
    assert list(root.glob(".ralph-*")) == []


def test_without_access_to_the_lock_nothing_is_removed(project: Path, tmp_path: Path) -> None:
    staged = _staged(_home_skills(tmp_path))
    lock = upstream.publication_lock_path()
    lock.unlink()
    lock.symlink_to(tmp_path / "nowhere")
    shutil.rmtree(project / ".opencode" / "skills" / _NAME)

    _start(project)

    assert staged.exists()
    assert _text(project / ".opencode" / "skills" / _NAME) == get_skill_content(_NAME)


def test_a_start_does_not_touch_a_project_another_start_is_installing(project: Path) -> None:
    root = project / ".opencode" / "skills"
    staged = _staged(root)
    (root / _NAME).rename(root / f".{_NAME}{upstream.BACKUP_SUFFIX}")
    with _held(root):
        _start(project)
        assert staged.exists()
        assert not (root / _NAME).exists()

    _start(project)

    assert not staged.exists()
    assert _text(root / _NAME) == get_skill_content(_NAME)


def test_an_asked_for_installation_waits_for_the_other_one(project: Path, tmp_path: Path) -> None:
    shutil.rmtree(_home_skills(tmp_path) / _NAME)
    released = threading.Event()
    held = _held(upstream.publication_lock_path())
    held.__enter__()

    def _release() -> None:
        released.set()
        held.__exit__(None, None, None)

    timer = threading.Timer(0.2, _release)
    timer.start()
    _state, failures = SkillManager().reinstall_baseline_skills(workspace_root=project)
    timer.join()

    assert released.is_set()
    assert failures == []
    assert _text(_home_skills(tmp_path) / _NAME) == get_skill_content(_NAME)


def test_skills_that_link_to_each_other_come_back(project: Path) -> None:
    main = project / ".opencode" / "skills" / _NAME
    second = project / ".claude" / "skills" / _NAME
    shutil.rmtree(main)
    second.unlink()
    main.symlink_to(second)
    second.symlink_to(main)

    _start(project)

    assert _text(main) == _text(second) == get_skill_content(_NAME)


def test_two_skills_of_one_folder_that_link_to_each_other_come_back(project: Path) -> None:
    root = project / ".opencode" / "skills"
    for name, other in ((_NAME, _OTHER), (_OTHER, _NAME)):
        shutil.rmtree(root / name)
        (root / name).symlink_to(other)

    _state, failures = SkillManager().reinstall_baseline_skills(workspace_root=project)

    assert failures == []
    assert [_text(root / name) for name in (_NAME, _OTHER)] == [
        get_skill_content(name) for name in (_NAME, _OTHER)
    ]


def test_a_link_to_a_circle_elsewhere_stays(project: Path, tmp_path: Path) -> None:
    circle = tmp_path / "circle"
    circle.symlink_to(circle)
    skill = project / ".opencode" / "skills" / _NAME
    shutil.rmtree(skill)
    skill.symlink_to(circle)

    _start(project)

    assert skill.readlink() == circle


def test_a_lock_on_the_project_folder_itself_changes_nothing(project: Path) -> None:
    skill = project / ".opencode" / "skills" / _NAME
    shutil.rmtree(skill)

    with _held(project):
        _start(project)

    assert _text(skill) == get_skill_content(_NAME)


def _make_old_on_a_layered_disk(skill: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    marker = skill / ".ralph-managed.json"
    recorded = json.loads(marker.read_text(encoding="utf-8"))
    recorded["installed_content_sha256"] = hashlib.sha256(b"# old\n").hexdigest()
    marker.write_text(json.dumps(recorded), encoding="utf-8")
    (skill / "SKILL.md").write_bytes(b"# old\n")
    real_replace = Path.replace

    def _as_on_a_layered_disk(self: Path, target: Path) -> Path:
        if self == skill:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _as_on_a_layered_disk)


def test_a_skill_folder_that_cannot_be_renamed_is_replaced(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill = project / ".opencode" / "skills" / _NAME
    _make_old_on_a_layered_disk(skill, monkeypatch)

    SkillManager().reinstall_baseline_skills(workspace_root=project)

    assert _text(skill) == get_skill_content(_NAME)


def test_a_copy_that_stops_halfway_never_looks_like_a_whole_skill(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skill = project / ".opencode" / "skills" / _NAME
    _make_old_on_a_layered_disk(skill, monkeypatch)
    unreadable = skill / "zz.md"
    unreadable.write_text("x", encoding="utf-8")
    unreadable.chmod(0)

    SkillManager().reinstall_baseline_skills(workspace_root=project)

    assert _text(skill) == "# old\n"
    assert sorted(entry.name for entry in skill.parent.glob(f".*{_NAME}*")) == []


def test_a_half_removed_skill_folder_comes_back(project: Path) -> None:
    skill = project / ".opencode" / "skills" / _NAME
    shutil.copytree(skill, skill.with_name(f".{_NAME}{upstream.BACKUP_SUFFIX}"))
    for name in ("SKILL.md", ".ralph-managed.json"):
        (skill / name).unlink()
    (skill / "left.md").write_text("rest\n", encoding="utf-8")

    _start(project)

    assert _text(skill) == get_skill_content(_NAME)
    assert not (skill / "left.md").exists()
