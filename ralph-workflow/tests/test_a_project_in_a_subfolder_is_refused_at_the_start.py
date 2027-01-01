from __future__ import annotations

import io
import subprocess
from typing import TYPE_CHECKING

import pytest
import typer
from rich.console import Console

from ralph.cli.commands import run as run_command
from ralph.cli.commands.init import init_command
from ralph.display.context import make_display_context
from ralph.git.commit_review import ensure_git_initialized
from ralph.git.subfolder_project import why_a_project_cannot_run_in
from ralph.workspace.scope import resolve_workspace_scope

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.display.context import DisplayContext

pytestmark = pytest.mark.subprocess_e2e

_IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.com")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *_IDENTITY, *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _commit(root: Path, *names: str) -> None:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(name, encoding="utf-8")
    _git(root, "add", "--", *names)
    _git(root, "commit", "--quiet", "-m", "files")


@pytest.fixture
def web(tmp_git_repo: Path) -> Path:
    _commit(tmp_git_repo, "web/PROMPT.md", "web/lib/a.css")
    (tmp_git_repo / "web/.agent").mkdir()
    (tmp_git_repo / "web/.agent/ralph-workflow.toml").write_text("", encoding="utf-8")
    return tmp_git_repo / "web"


@pytest.fixture
def display() -> tuple[DisplayContext, Callable[[], str]]:
    out = io.StringIO()
    console = Console(file=out, force_terminal=False, width=900, color_system=None)
    context = make_display_context(console=console, env={})
    return context, lambda: " ".join(out.getvalue().split())


def _everything(root: Path) -> tuple[str, str]:
    return _git(root, "status", "--porcelain", "--ignored", "-uall"), _git(root, "for-each-ref")


@pytest.mark.parametrize("resume", [False, True])
def test_a_run_is_refused_before_it_writes_anything(
    web: Path,
    display: tuple[DisplayContext, Callable[[], str]],
    monkeypatch: pytest.MonkeyPatch,
    resume: bool,
) -> None:
    before = _everything(web.parent)
    monkeypatch.chdir(web / "lib")
    monkeypatch.setattr(
        run_command, "effective_session_mcp_servers", lambda _root: pytest.fail("the run started")
    )

    exit_code = run_command.run_pipeline(resume=resume, display_context=display[0])

    assert exit_code == 2
    assert f"{web} is a subfolder of the git repository {web.parent}." in display[1]()
    assert "does not support a project in a subfolder yet" in display[1]()
    assert f"run it in {web.parent}: move PROMPT.md and .agent/ralph-workflow.toml" in display[1]()
    assert f"make {web} a git repository or worktree of its own" in display[1]()
    assert _everything(web.parent) == before


def test_init_in_a_subfolder_creates_no_setup(
    web: Path,
    display: tuple[DisplayContext, Callable[[], str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _everything(web.parent)
    monkeypatch.chdir(web / "lib")

    with pytest.raises(typer.Exit) as refused:
        init_command(display_context=display[0])

    assert refused.value.exit_code == 2
    assert f"{web / 'lib'} is a subfolder of the git repository {web.parent}." in display[1]()
    assert _everything(web.parent) == before


def test_a_start_from_a_subfolder_without_settings_of_its_own_uses_the_top_folder(
    tmp_git_repo: Path,
) -> None:
    (tmp_git_repo / "src").mkdir()
    linked = tmp_git_repo.parent / "link"
    linked.symlink_to(tmp_git_repo)

    for start in (tmp_git_repo / "src", linked, linked / "src"):
        assert why_a_project_cannot_run_in(resolve_workspace_scope(start).root) == ""
    assert why_a_project_cannot_run_in(linked) == ""


def test_folders_with_a_git_of_their_own_or_without_any_are_not_refused(
    web: Path, tmp_path: Path
) -> None:
    top = web.parent
    _git(top, "worktree", "add", "--quiet", str(top / "web/worktree"))
    _git(top, "clone", "--quiet", "--bare", str(top), str(tmp_path / "bare"))
    _git(tmp_path / "bare", "worktree", "add", "--quiet", "-b", "other", str(tmp_path / "beside"))
    source = str(tmp_path / "bare")
    allowed = ("-c", "protocol.file.allow=always")
    _git(top, *allowed, "submodule", "--quiet", "add", source, "web/module")
    _git(top, "commit", "--quiet", "-m", "module")
    _git(top, "clone", "--quiet", source, str(top / "web/clone"))
    (top / "web/new").mkdir()
    _git(top / "web/new", "init", "--quiet")
    (tmp_path / "plain").mkdir()
    (tmp_path / "alone").mkdir()
    _git(tmp_path / "alone", "init", "--quiet")

    for folder in (
        top,
        top / "web/worktree",
        tmp_path / "beside",
        top / "web/module",
        top / "web/clone",
        top / "web/new",
        tmp_path / "plain",
        tmp_path / "alone",
    ):
        assert why_a_project_cannot_run_in(folder) == "", folder


def test_an_empty_repository_left_by_an_earlier_version_is_named(web: Path) -> None:
    _git(web, "init", "--quiet")
    tree = _git(web, "write-tree").strip()
    seal = _git(web, "commit-tree", "-m", "proposal seal", tree).strip()
    _git(web, "update-ref", "refs/ralph/proposals/run/1", seal)

    told = why_a_project_cannot_run_in(web)

    assert f"{web} is a git repository without any commit" in told
    assert f"belong to the git repository {web.parent}" in told
    assert f"delete {web / '.git'} and run Ralph Workflow in {web.parent}" in told
    assert (web / ".git").is_dir()
    _commit(web, "PROMPT.md")
    assert why_a_project_cannot_run_in(web) == ""
    _git(web, "checkout", "--quiet", "--orphan", "fresh")
    assert why_a_project_cannot_run_in(web) == ""


def test_a_repository_git_cannot_read_is_not_called_empty(web: Path) -> None:
    (web / ".git").write_text(f"gitdir: {web.parent / 'gone'}\n", encoding="utf-8")

    assert why_a_project_cannot_run_in(web) == ""


def test_init_names_the_lost_git_of_a_run_first(
    web: Path,
    display: tuple[DisplayContext, Callable[[], str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (web / ".agent/repository-of-the-run").write_text(".", encoding="utf-8")
    monkeypatch.chdir(web)

    with pytest.raises(typer.Exit):
        init_command(display_context=display[0])

    assert "belongs to the repository in" in display[1]()
    assert "does not support a project in a subfolder" not in display[1]()


def test_no_repository_is_created_inside_another_one(web: Path, tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="inside the git repository"):
        ensure_git_initialized(web)

    assert not (web / ".git").exists()
    (tmp_path / "plain").mkdir()
    ensure_git_initialized(tmp_path / "plain")
    assert (tmp_path / "plain/.git").is_dir()
