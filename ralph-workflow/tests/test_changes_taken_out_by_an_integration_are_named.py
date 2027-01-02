from __future__ import annotations

import os
import shlex
import subprocess
import tarfile
import time
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git import git_command_queue
from ralph.git.git_run_result import GitRunResult
from ralph.pipeline.integration_attempt_ledger import AttemptLedger
from ralph.pipeline.integration_decision import CleanupLadderRung
from ralph.pipeline.integration_ladder import LadderStepResult, run_ladder_rung
from ralph.pipeline.integration_preservation_bundle import (
    mark_changes_as_taken_out,
    name_changes_that_are_not_back,
    preserve_integration_state,
    prune_expired_preservation_bundles,
)
from ralph.project_policy.integration_recovery import recover_interrupted_integration
from ralph.workspace.scope import WorkspaceScope
from tests._integration_ladder_fakes import (
    _SIG,
    _seed_budget,
    _seed_salvage,
    _seed_terminal_rungs,
)
from tests._non_ascii_filename import write_non_ascii_file

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_every_kind_of_change_is_back_after_the_reset": (
        "Exercise non-ASCII paths even on filesystems that reject invalid UTF-8 bytes."
    ),
}

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_DAY = 24 * 60 * 60
_MINE = "work in progress\n"


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, timeout=20
    )
    return done.stdout.strip()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "my project"
    root.mkdir()
    _git(root, "init", "-qb", "main")
    _git(root, "config", "user.name", "Ralph Test")
    _git(root, "config", "user.email", "test@ralph.internal")
    for name in ("work.txt", "other.txt"):
        (root / name).write_text("committed\n", encoding="utf-8")
    (root / ".gitignore").write_text(".agent/\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    (root / "work.txt").write_text(_MINE, encoding="utf-8")
    return root


@pytest.fixture
def shown() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="WARNING")
    yield lines
    logger.remove(sink)


def _last_resort(root: Path) -> LadderStepResult:
    ledger = AttemptLedger(root)
    _seed_terminal_rungs(ledger)
    _seed_salvage(ledger)
    _seed_budget(ledger)
    return run_ladder_rung(
        CleanupLadderRung.LAST_RESORT,
        root=root,
        ledger=ledger,
        feature_tip=_git(root, "rev-parse", "HEAD"),
        decided_signature=_SIG,
        fresh_signature=_SIG,
    )


def _after_the_reset(
    monkeypatch: pytest.MonkeyPatch, then: Callable[[], None], *, reports: int = 0
) -> None:
    route = git_command_queue.route_run_git

    def _route(args: Sequence[str], **kwargs: object) -> GitRunResult:
        answer = route(args, **kwargs)
        if kwargs["label"] != "integration-ladder:reset-hard":
            return answer
        then()
        return GitRunResult(args=tuple(args), returncode=reports, stdout="", stderr="injected")

    monkeypatch.setattr(git_command_queue, "route_run_git", _route)


def _told(shown: list[str], root: Path) -> list[str]:
    shown.clear()
    name_changes_that_are_not_back(root, root / ".agent")
    return [line for line in shown if "took uncommitted changes out of" in line]


def test_changes_are_put_back_when_the_reset_worked_but_reported_an_error(
    project: Path, monkeypatch: pytest.MonkeyPatch, shown: list[str]
) -> None:
    _after_the_reset(monkeypatch, lambda: None, reports=1)

    step = _last_resort(project)

    assert step.reason.startswith("failed:reset-hard:")
    assert (project / "work.txt").read_text(encoding="utf-8") == _MINE
    assert _told(shown, project) == []


def test_a_reset_that_did_nothing_leaves_the_changes_and_no_reminder(
    project: Path, monkeypatch: pytest.MonkeyPatch, shown: list[str]
) -> None:
    route = git_command_queue.route_run_git

    def _route(args: Sequence[str], **kwargs: object) -> GitRunResult:
        if kwargs["label"] == "integration-ladder:reset-hard":
            return GitRunResult(args=tuple(args), returncode=128, stdout="", stderr="locked")
        return route(args, **kwargs)

    monkeypatch.setattr(git_command_queue, "route_run_git", _route)

    _last_resort(project)

    assert (project / "work.txt").read_text(encoding="utf-8") == _MINE
    assert _told(shown, project) == []


@pytest.mark.parametrize("reports", [0, 1])
def test_changes_that_cannot_go_back_are_named_with_their_copy_and_last_day(
    project: Path, monkeypatch: pytest.MonkeyPatch, shown: list[str], reports: int
) -> None:
    work = project / "work.txt"
    _after_the_reset(
        monkeypatch, lambda: work.write_text("newer\n", encoding="utf-8") and None, reports=reports
    )

    _last_resort(project)

    assert work.read_text(encoding="utf-8") == "newer\n"
    last_day = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 90 * _DAY))
    (at_once,) = [line for line in shown if "uncommitted changes are missing" in line]
    (at_start,) = _told(shown, project)
    for message in (at_once, at_start):
        assert "work.diff" in message
        assert "(1): work.txt" in message
        assert f"deleted on {last_day}" in message


@pytest.mark.parametrize("silent", ["reapply-index-path", "top-folder"])
def test_git_not_answering_after_the_reset_is_never_silent(
    project: Path, monkeypatch: pytest.MonkeyPatch, shown: list[str], silent: str
) -> None:
    route = git_command_queue.route_run_git
    asked: list[object] = []

    def _route(args: Sequence[str], **kwargs: object) -> GitRunResult:
        asked.append(kwargs["label"])
        after_the_reset = "integration-ladder:reset-hard" in asked
        if after_the_reset and kwargs["label"] == f"integration-preservation:{silent}":
            raise subprocess.TimeoutExpired("git", 1)
        return route(args, **kwargs)

    with monkeypatch.context() as slow:
        slow.setattr(git_command_queue, "route_run_git", _route)
        _last_resort(project)

    at_once = [line for line in shown if "uncommitted changes are missing" in line]
    back = (project / "work.txt").read_text(encoding="utf-8") == _MINE
    assert back is (silent == "reapply-index-path")
    assert len(at_once) == len(_told(shown, project)) == int(not back)


def test_changes_lost_by_a_kill_are_named_at_the_next_start_until_they_are_back(
    project: Path, monkeypatch: pytest.MonkeyPatch, shown: list[str]
) -> None:
    def _killed() -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as killed:
        _after_the_reset(killed, _killed)
        with pytest.raises(KeyboardInterrupt):
            _last_resort(project)
    assert (project / "work.txt").read_text(encoding="utf-8") == "committed\n"

    shown.clear()
    config = UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}})
    recover_interrupted_integration(WorkspaceScope(project), config, lambda: None)
    assert len([line for line in shown if "took uncommitted changes out of" in line]) == 1

    (message,) = _told(shown, project)
    command = message.partition("run in ")[2].partition(": ")[2].partition(". If they")[0]
    subprocess.run(shlex.split(command), cwd=project, check=True, timeout=20)

    assert (project / "work.txt").read_text(encoding="utf-8") == _MINE
    assert _told(shown, project) == []


def test_only_changes_that_are_not_back_are_kept_for_90_days(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert preserve_integration_state(project, state_dir=project / ".agent", target="main")
    with monkeypatch.context() as blocked:
        _after_the_reset(
            blocked,
            lambda: (project / "work.txt").write_text("newer\n", encoding="utf-8") and None,
        )
        _last_resort(project)
    state_dir = project / ".agent"
    folders = set((state_dir / "integration-preservation").iterdir())
    now = time.time()

    (returned,) = prune_expired_preservation_bundles(state_dir, now=now + 2 * _DAY)
    assert prune_expired_preservation_bundles(state_dir, now=now + 89 * _DAY) == ()
    (kept,) = folders - {returned}
    assert (kept / "work.diff").is_file()
    assert prune_expired_preservation_bundles(state_dir, now=now + 91 * _DAY) == (kept,)


_SERVICE = (
    "    image: app\n    user: app\n    restart: always\n    retries: {}\n"
    "    timeout: 30\n    log: full\n    init: true\n"
)


def _with_twin_services(root: Path) -> str:
    compose = root / "compose.yml"
    text = "top:\n  a:\n" + _SERVICE + "  gap: 1\n  b:\n" + _SERVICE + "end:\n  - 1\n  - 2\n"
    compose.write_text(text.format(1, 5), encoding="utf-8")
    _git(root, "add", "compose.yml")
    _git(root, "commit", "-qm", "two services")
    compose.write_text(text.format(5, 5), encoding="utf-8")
    return text.format(5, 5)


def test_a_change_is_put_back_although_the_same_lines_stand_elsewhere(
    project: Path, shown: list[str]
) -> None:
    mine = _with_twin_services(project)
    (project / "work.txt").write_text("committed\n", encoding="utf-8")

    _last_resort(project)

    assert (project / "compose.yml").read_text(encoding="utf-8") == mine
    assert _told(shown, project) == []


def test_a_change_lost_by_a_kill_stays_named_although_the_same_lines_stand_elsewhere(
    project: Path, monkeypatch: pytest.MonkeyPatch, shown: list[str]
) -> None:
    _with_twin_services(project)
    (project / "work.txt").write_text("committed\n", encoding="utf-8")

    def _killed() -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as killed:
        _after_the_reset(killed, _killed)
        with pytest.raises(KeyboardInterrupt):
            _last_resort(project)

    (message,) = _told(shown, project)
    assert "compose.yml" in message


def test_every_kind_of_change_is_back_after_the_reset(project: Path, shown: list[str]) -> None:
    for name in ("gone.txt", "tool.sh", "blob.bin", "kind.txt"):
        (project / name).write_bytes(b"\0one" if name == "blob.bin" else b"one\n")
    (project / "link").symlink_to("work.txt")
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "more files")
    (project / "gone.txt").unlink()
    (project / "tool.sh").chmod(0o755)
    (project / "blob.bin").write_bytes(b"\0two")
    (project / "link").unlink()
    (project / "link").symlink_to("other.txt")
    (project / "kind.txt").unlink()
    (project / "kind.txt").symlink_to("other.txt")
    odd = write_non_ascii_file(project, b"odd [n]\xff.txt", "new\n")
    _git(project, "add", "--", f":(literal){odd.name}")

    _last_resort(project)

    assert not (project / "gone.txt").exists()
    assert os.access(project / "tool.sh", os.X_OK)
    assert (project / "blob.bin").read_bytes() == b"\0two"
    assert str((project / "link").readlink()) == "other.txt"
    assert str((project / "kind.txt").readlink()) == "other.txt"
    assert odd.read_text(encoding="utf-8") == "new\n"
    (archive,) = project.glob(".agent/integration-preservation/*/worktree.tar")
    with tarfile.open(archive) as saved:
        assert odd.name in saved.getnames()
    assert (project / "work.txt").read_text(encoding="utf-8") == _MINE
    assert [line for line in shown if "uncommitted changes are missing" in line] == []
    assert _told(shown, project) == []


def test_one_copy_that_cannot_be_compared_does_not_hide_the_others(
    project: Path, monkeypatch: pytest.MonkeyPatch, shown: list[str]
) -> None:
    for _ in range(2):
        (project / "work.txt").write_text(_MINE, encoding="utf-8")
        bundle = preserve_integration_state(project, state_dir=project / ".agent", target="main")
        assert bundle is not None
        assert mark_changes_as_taken_out(bundle)
    (project / "work.txt").write_text("committed\n", encoding="utf-8")
    route = git_command_queue.route_run_git
    failed: list[object] = []

    def _route(args: Sequence[str], **kwargs: object) -> GitRunResult:
        if kwargs["label"] == "integration-preservation:list-work-diff" and not failed:
            failed.append(args)
            raise subprocess.TimeoutExpired("git", 1)
        return route(args, **kwargs)

    monkeypatch.setattr(git_command_queue, "route_run_git", _route)

    named = _told(shown, project)

    folders = list((project / ".agent" / "integration-preservation").iterdir())
    assert len(named) == len(folders)
    assert all(any(str(folder) in line for line in named) for folder in folders)


def test_windows_line_endings_that_git_leaves_alone_raise_no_alarm(
    project: Path, shown: list[str]
) -> None:
    windows = project / "windows.txt"
    windows.write_bytes(b"one\r\ntwo\r\n")
    _git(project, "add", "windows.txt")
    _git(project, "commit", "-qm", "windows")
    (project / ".gitattributes").write_text("* text=auto\n", encoding="utf-8")
    _git(project, "add", ".gitattributes")
    _git(project, "commit", "-qm", "attributes")
    windows.write_bytes(b"one\r\nmine\r\n")

    _last_resort(project)

    assert windows.read_bytes() == b"one\r\nmine\r\n"
    assert [line for line in shown if "uncommitted changes are missing" in line] == []
    assert _told(shown, project) == []


@pytest.mark.parametrize("meanwhile", ["lost", "only line endings"])
def test_a_lost_edit_that_git_does_not_show_is_named_with_its_copy(
    project: Path, monkeypatch: pytest.MonkeyPatch, shown: list[str], meanwhile: str
) -> None:
    other = project / "other.txt"
    _git(project, "update-index", "--assume-unchanged", "other.txt")
    other.write_bytes(b"only here\n")
    replaced = b"committed\n" if meanwhile == "lost" else b"only here\r\n"
    _after_the_reset(monkeypatch, lambda: other.write_bytes(replaced) and None)

    _last_resort(project)

    assert (project / "work.txt").read_text(encoding="utf-8") == _MINE
    at_once = [line for line in shown if "uncommitted changes are missing" in line]
    at_start = _told(shown, project)
    if meanwhile != "lost":
        assert at_once == at_start == []
        return
    assert len(at_once) == len(at_start) == 1
    for (message,) in (at_once, at_start):
        assert "(1): other.txt" in message
        command = message.partition("If they do not fit, ")[2].partition(" <file>")[0]
        subprocess.run([*shlex.split(command), "other.txt"], check=True, timeout=20)
        assert other.read_bytes() == b"only here\n"
    assert _told(shown, project) == []


def test_a_hidden_edit_is_named_although_nothing_else_was_changed(
    project: Path, shown: list[str]
) -> None:
    (project / "work.txt").write_text("committed\n", encoding="utf-8")
    _git(project, "update-index", "--assume-unchanged", "other.txt")
    (project / "other.txt").write_bytes(b"only in this folder\n")

    _last_resort(project)

    at_once = [line for line in shown if "uncommitted changes are missing" in line]
    at_start = _told(shown, project)
    assert (project / "other.txt").read_bytes() == b"committed\n"
    assert len(at_once) == len(at_start) == 1
    assert all("(1): other.txt" in message for message in (*at_once, *at_start))


def test_a_touched_file_is_not_taken_for_a_hidden_edit(
    project: Path, monkeypatch: pytest.MonkeyPatch, shown: list[str]
) -> None:
    other = project / "other.txt"
    os.utime(other, (1, 1))
    _after_the_reset(monkeypatch, lambda: other.write_bytes(b"from the target\n") and None)

    _last_resort(project)

    assert [line for line in shown if "uncommitted changes are missing" in line] == []
    assert _told(shown, project) == []
