from __future__ import annotations

import itertools
import shlex
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.git.subprocess_runner import GitRunResult, run_git
from ralph.pipeline import integration_preservation_bundle
from ralph.pipeline.integration_attempt_ledger import AttemptLedger
from ralph.pipeline.integration_ladder import (
    default_file_quarantine,
    default_git_plumbing,
    quarantine_and_restore,
)
from ralph.pipeline.integration_preservation_bundle import (
    preserve_integration_state,
    reapply_preserved_progress,
)
from tests._fake_git_clock import FakeClock

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ralph.git.subprocess_runner import GitRunOptions

pytestmark = pytest.mark.subprocess_e2e

_SETTINGS = {
    "apply.ignoreWhitespace": "change",
    "apply.whitespace": "error-all",
    "color.ui": "always",
    "diff.context": "0",
    "diff.external": "false",
    "diff.noprefix": "true",
    "diff.up.textconv": "wc",
}
_FILES = ("long.txt", "latin.txt", "picture.bin", "removed.txt")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _contents(root: Path) -> dict[str, bytes | None]:
    return {name: (root / name).read_bytes() if (root / name).exists() else None for name in _FILES}


@pytest.fixture
def changed(tmp_git_repo: Path) -> Path:
    root = tmp_git_repo
    (root / "long.txt").write_text("".join(f"line {number}\n" for number in range(9)))
    (root / "latin.txt").write_bytes(b"plain\n")
    (root / "picture.bin").write_bytes(b"\0\1")
    (root / "removed.txt").write_text("removed\n")
    (root / ".gitattributes").write_text("long.txt diff=up\n")
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "base")
    (root / "long.txt").write_text("".join(f"line {number}\n" for number in range(8)) + "last \n")
    (root / "latin.txt").write_bytes(b"plain\ncaf\xe9\n")
    (root / "picture.bin").write_bytes(b"\0\2")
    (root / "removed.txt").unlink()
    return root


@pytest.mark.parametrize("settings", [{}, _SETTINGS, {"core.bigFileThreshold": "1"}])
def test_saved_changes_can_be_put_back(
    changed: Path, tmp_path: Path, settings: dict[str, str]
) -> None:
    for name, value in settings.items():
        _git(changed, "config", name, value)
    before = _contents(changed)
    bundle = preserve_integration_state(changed, state_dir=tmp_path / "state", target="HEAD")
    sidecar = tmp_path / "sidecar.patch"
    assert bundle is not None
    assert default_git_plumbing().write_patch(changed, _FILES, sidecar)

    _git(changed, "reset", "--quiet", "--hard")
    assert reapply_preserved_progress(changed, bundle)
    assert _contents(changed) == before

    _git(changed, "reset", "--quiet", "--hard")
    _git(changed, "-c", "apply.whitespace=nowarn", "apply", str(sidecar))
    assert _contents(changed) == before


def test_changes_that_could_not_be_saved_are_not_reported_as_saved(
    changed: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(
        args: tuple[str, ...], *, cwd: Path, label: str, **more: GitRunOptions
    ) -> GitRunResult:
        if label == "integration-preservation:work-diff":
            return GitRunResult(args=("git", *args), returncode=124, stdout="", stderr="slow")
        return run_git(args, cwd=cwd, label=label, **more)

    monkeypatch.setattr(integration_preservation_bundle, "run_git", failing)

    assert preserve_integration_state(changed, state_dir=tmp_path / "state", target="HEAD") is None


def test_changes_that_do_not_fit_any_more_are_named_with_their_copies(
    changed: Path, tmp_path: Path
) -> None:
    bundle = preserve_integration_state(changed, state_dir=tmp_path / "state", target="HEAD")
    assert bundle is not None
    _git(changed, "reset", "--quiet", "--hard")
    (changed / "long.txt").write_text("something else\n")
    before = _contents(changed)
    shown: list[str] = []
    sink = logger.add(lambda message: shown.append(str(message)), level="ERROR")
    try:
        assert not reapply_preserved_progress(changed, bundle)
    finally:
        logger.remove(sink)

    (message,) = [line for line in shown if "uncommitted changes are missing" in line]
    assert bundle.work_diff in message
    assert f"copies in {bundle.worktree_archive} (3): latin.txt, long.txt, picture.bin" in message
    assert "(1): removed.txt" in message
    assert _contents(changed) == before
    command = message.partition("If they do not fit, ")[2].partition(" <file>")[0]
    subprocess.run((*shlex.split(command), "latin.txt"), check=True)
    assert (changed / "latin.txt").read_bytes() == b"plain\ncaf\xe9\n"


def test_a_folder_without_git_is_not_reported_as_having_nothing_to_save(tmp_path: Path) -> None:
    shown: list[str] = []
    sink = logger.add(lambda message: shown.append(str(message)), level="WARNING")
    try:
        preserve_integration_state(tmp_path, state_dir=tmp_path / "state", target="HEAD")
    finally:
        logger.remove(sink)

    assert any("nobody can tell whether it holds uncommitted changes" in line for line in shown)


def test_changes_of_the_surrounding_repository_are_never_saved_as_those_of_the_folder(
    changed: Path, tmp_path: Path
) -> None:
    (changed / "run" / ".git").mkdir(parents=True)

    saved = preserve_integration_state(changed / "run", state_dir=tmp_path / "state", target="HEAD")

    assert saved is None


@pytest.fixture
def shown() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="ERROR")
    yield lines
    logger.remove(sink)


def test_the_saved_changes_are_named_when_nobody_can_tell_whose_folder_it_is(
    changed: Path, tmp_path: Path, shown: list[str]
) -> None:
    bundle = preserve_integration_state(changed, state_dir=tmp_path / "state", target="HEAD")
    assert bundle is not None
    before = _contents(changed)
    lost = changed / "run"
    lost.mkdir()
    registered = changed / ".git" / "worktrees" / "run" / "gitdir"
    registered.parent.mkdir(parents=True)
    registered.write_text(f"{lost / '.git'}\n", encoding="utf-8")
    registered.chmod(0)
    try:
        assert not reapply_preserved_progress(lost, replace(bundle, index_copy=None))
    finally:
        registered.chmod(0o600)

    assert any(bundle.work_diff in line for line in shown)
    assert _contents(changed) == before


@pytest.fixture
def project(tmp_git_repo: Path) -> Path:
    folder = tmp_git_repo / "project"
    folder.mkdir()
    for path in (tmp_git_repo / "outer.txt", folder / "app.txt"):
        path.write_text("base\n", encoding="utf-8")
    _git(tmp_git_repo, "add", "--all")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "base")
    (tmp_git_repo / ".git" / "rr-cache").mkdir()
    for path in (tmp_git_repo / "outer.txt", folder / "app.txt"):
        path.write_text("developed\n", encoding="utf-8")
    return folder


def _developed(project: Path) -> bool:
    files = (project / "app.txt", project.parent / "outer.txt")
    return all(path.read_text(encoding="utf-8") == "developed\n" for path in files)


_GROUPS = 4


class _OneFailure:
    def __init__(self, number: int) -> None:
        self.left = number

    def __call__(
        self, args: tuple[str, ...], *, cwd: Path, label: str, **more: GitRunOptions
    ) -> GitRunResult:
        self.left -= 1
        if self.left == 0:
            return GitRunResult(args=("git", *args), returncode=128, stdout="", stderr="no answer")
        return run_git(args, cwd=cwd, label=label, **more)


@pytest.mark.parametrize("first", range(1, _GROUPS + 1))
def test_no_single_failed_git_call_makes_incomplete_changes_count_as_saved(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: int
) -> None:
    whole = preserve_integration_state(project, state_dir=tmp_path / "state", target="HEAD")
    assert whole is not None
    refused = 0
    for number in itertools.count(first, _GROUPS):
        failure = _OneFailure(number)
        monkeypatch.setattr(integration_preservation_bundle, "run_git", failure)
        bundle = preserve_integration_state(project, state_dir=tmp_path / "state", target="HEAD")
        if failure.left > 0:
            break
        if bundle is None:
            refused += 1
            continue
        assert Path(bundle.work_diff).read_bytes() == Path(whole.work_diff).read_bytes()
        assert "no answer" in " ".join(bundle.carry_failures)
    assert refused > 1


@pytest.mark.parametrize("first", range(1, _GROUPS + 1))
def test_no_single_failed_git_call_makes_missing_changes_count_as_back(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shown: list[str], first: int
) -> None:
    bundle = preserve_integration_state(project, state_dir=tmp_path / "state", target="HEAD")
    assert bundle is not None
    saved = Path(bundle.work_diff).read_bytes()
    refused = 0
    for number in itertools.count(first, _GROUPS):
        _git(project, "reset", "--quiet", "--hard")
        shown.clear()
        failure = _OneFailure(number)
        monkeypatch.setattr(integration_preservation_bundle, "run_git", failure)
        back = reapply_preserved_progress(project, bundle)
        if failure.left > 0:
            break
        assert _developed(project) or not back
        assert back or bundle.work_diff in " ".join(shown)
        assert Path(bundle.work_diff).read_bytes() == saved
        refused += not back
    assert refused > 1
    assert back
    assert _developed(project)


def test_a_diff_that_lacks_a_change_is_not_accepted(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def shorter(
        args: tuple[str, ...], *, cwd: Path, label: str, **more: GitRunOptions
    ) -> GitRunResult:
        only = ("--", "app.txt") if label == "integration-preservation:work-diff" else ()
        return run_git((*args, *only), cwd=cwd, label=label, **more)

    monkeypatch.setattr(integration_preservation_bundle, "run_git", shorter)

    assert preserve_integration_state(project, state_dir=tmp_path / "state", target="HEAD") is None


def test_the_copies_of_a_project_in_a_subfolder_are_named(
    project: Path, tmp_path: Path, shown: list[str]
) -> None:
    bundle = preserve_integration_state(project, state_dir=tmp_path / "state", target="HEAD")
    assert bundle is not None
    (project / "app.txt").write_text("something else\n", encoding="utf-8")

    assert not reapply_preserved_progress(project, bundle)

    message = " ".join(shown)
    assert f"copies in {bundle.worktree_archive} (1): app.txt" in message
    assert "(1): outer.txt" in message


@pytest.mark.parametrize("saved", [True, False])
def test_a_project_in_a_subfolder_is_only_reset_with_saved_changes(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shown: list[str],
    *,
    saved: bool,
) -> None:
    new = project / "new[1]*.txt"
    new.write_text("new\n", encoding="utf-8")
    _git(project, "add", "--all")
    (project / "blocked.txt").write_text("in the way\n", encoding="utf-8")
    if not saved:
        monkeypatch.setattr(integration_preservation_bundle, "run_git", _OneFailure(1))

    step = quarantine_and_restore(
        project,
        paths=("blocked.txt",),
        git=default_git_plumbing(),
        fs=default_file_quarantine(),
        ledger=AttemptLedger(project),
        state_dir=tmp_path / "state",
        clock=FakeClock(),
    )

    assert step.outcome == ("succeeded" if saved else "failed")
    assert _developed(project)
    assert new.read_text(encoding="utf-8") == "new\n"
    assert shown == [] or not saved


def test_a_project_in_a_subfolder_keeps_all_changes_of_its_repository(
    changed: Path, tmp_path: Path
) -> None:
    project = changed / "project"
    project.mkdir()
    (project / "app.txt").write_text("base\n", encoding="utf-8")
    _git(changed, "add", "project")
    _git(changed, "commit", "--quiet", "-m", "project", "--", "project")
    (project / "app.txt").write_text("developed\n", encoding="utf-8")
    before = _contents(changed)

    bundle = preserve_integration_state(project, state_dir=tmp_path / "state", target="HEAD")

    assert bundle is not None
    assert default_git_plumbing().reset_hard(project, "HEAD")
    assert _contents(changed) != before
    assert reapply_preserved_progress(project, bundle)
    assert _contents(changed) == before
    assert (project / "app.txt").read_text(encoding="utf-8") == "developed\n"
