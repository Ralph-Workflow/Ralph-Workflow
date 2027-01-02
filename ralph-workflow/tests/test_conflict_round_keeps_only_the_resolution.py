from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.pipeline.conflict_resolution import state_before_agent
from ralph.pipeline.conflict_resolution.rebase_loop import RebaseStop, resolve_rebase_in_progress
from ralph.pipeline.conflict_resolution.state_before_agent import (
    put_back_unrequested,
    record_state_before_agent,
)

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.git.git_run_result import GitRunResult

pytestmark = pytest.mark.subprocess_e2e

_IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
_FILES = ("conflict", "other", "gone", "moved", "tool", "picked", "left", "unstaged")


def _git(root: Path, *args: str, ok: bool = True) -> str:
    done = subprocess.run(
        ("git", *_IDENTITY, *args), cwd=root, check=False, capture_output=True, text=True
    )
    assert done.returncode == 0 or not ok, done.stderr
    return done.stdout


@pytest.fixture
def project(tmp_git_repo: Path) -> Path:
    root = tmp_git_repo
    for name in _FILES:
        (root / name).write_text(f"{name}\n", encoding="utf-8")
    module = root / "module"
    module.mkdir()
    _git(module, "init", "--quiet")
    _git(module, "commit", "--quiet", "--allow-empty", "-m", "one")
    _git(module, "commit", "--quiet", "--allow-empty", "-m", "two")
    _git(module, "checkout", "--quiet", "HEAD~1")
    _git(root, "-c", "advice.addEmbeddedRepo=false", "add", "--", "module", *_FILES)
    (root / ".agent").mkdir(exist_ok=True)
    (root / ".agent/shared").write_text("shared\n", encoding="utf-8")
    _git(root, "add", "--force", ".agent/shared")
    _git(root, "commit", "--quiet", "-m", "base")
    return root


@pytest.fixture
def paused(project: Path) -> Path:
    _git(project, "checkout", "--quiet", "-b", "work")
    for name in ("conflict", "picked", "left", ".agent/shared"):
        (project / name).write_text("the commit\n", encoding="utf-8")
    _git(project, "commit", "--quiet", "-am", "work")
    _git(project, "checkout", "--quiet", "-b", "target", "HEAD~1")
    (project / "conflict").write_text("landed\n", encoding="utf-8")
    _git(project, "commit", "--quiet", "-am", "landed")
    _git(project, "checkout", "--quiet", "work")
    _git(project, "rebase", "target", ok=False)
    return project


def _change_everything(root: Path) -> None:
    for name in ("other", "picked", "new", ".agent/shared"):
        (root / name).write_text("stray\n", encoding="utf-8")
    (root / "tool").chmod(0o755)
    tip = _git(root / "module", "rev-list", "--all", "--max-count=1").strip()
    _git(root / "module", "checkout", "--quiet", tip)
    _git(root, "add", "--force", "other", "picked", "new", "tool", "module", ".agent/shared")
    _git(root, "rm", "--quiet", "gone")
    _git(root, "mv", "moved", "renamed")
    _git(root, "restore", "--source=HEAD", "--staged", "--worktree", "left")
    (root / "unstaged").write_text("stray\n", encoding="utf-8")


def _state(root: Path) -> tuple[str, str]:
    return _git(root, "ls-files", "-s", "-v"), _git(root, "status", "--porcelain")


def _kept(root: Path) -> str:
    return _git(root, "for-each-ref", "--format=%(refname)", "refs/ralph-kept/").strip()


def _solve(root: Path) -> None:
    (root / "conflict").write_text("both\n", encoding="utf-8")


def _what_the_commit_changed(root: Path) -> str:
    return _git(root, "diff", "--name-status", "--no-renames", "target", "HEAD")


def test_a_round_commits_the_resolution_and_nothing_else(paused: Path) -> None:
    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        _solve(root)
        _change_everything(root)
        return True

    assert resolve_rebase_in_progress(paused, "target", _resolve) is True

    changed = ("conflict", ".agent/shared", "left", "picked")
    assert _what_the_commit_changed(paused).split() == [
        word for path in sorted(changed) for word in ("M", path)
    ]
    assert _git(paused, "show", *(f"HEAD:{path}" for path in changed)) == (
        "both\n" + 3 * "the commit\n"
    )
    assert _state(paused)[1] == " M .agent/shared\n"
    assert not (paused / "new").exists()
    kept = _kept(paused)
    for path in ("files/new", "files/unstaged", "staged/picked", "staged/.agent/shared"):
        assert _git(paused, "show", f"{kept}:{path}") == "stray\n"
    message = _git(paused, "show", "--no-patch", "--format=%b", kept)
    assert message.split("\n")[0] == "deleted: gone"
    assert "mode" not in message


@pytest.mark.parametrize("error", [None, ValueError])
def test_an_agent_that_gave_up_leaves_nothing_for_the_next_one(
    paused: Path, error: type[Exception] | None
) -> None:
    def _give_up(root: Path, _target: str, _stop: RebaseStop) -> bool:
        _change_everything(root)
        if error is not None:
            raise error
        return False

    before = _state(paused)
    assert resolve_rebase_in_progress(paused, "target", _give_up) is False

    (paused / ".agent/shared").write_text("the commit\n", encoding="utf-8")
    assert _state(paused) == before


def test_nothing_is_committed_when_a_path_cannot_be_put_back(
    paused: Path,
) -> None:
    told: list[str] = []

    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        _solve(root)
        (root / "other").unlink()
        (root / "other").mkdir()
        (root / "other/work").write_text("kept\n", encoding="utf-8")
        return True

    (paused / ".git/info/exclude").write_text("work\n", encoding="utf-8")
    head = _git(paused, "rev-parse", "HEAD")

    sink = logger.add(told.append, level="WARNING")
    try:
        assert resolve_rebase_in_progress(paused, "target", _resolve) is False
    finally:
        logger.remove(sink)

    assert _git(paused, "rev-parse", "HEAD") == head
    assert (paused / "conflict").read_text(encoding="utf-8") == "both\n"
    assert (paused / "other/work").read_text(encoding="utf-8") == "kept\n"
    assert "['other']; they could not be reverted" in "".join(told)


def test_what_the_user_had_staged_edited_or_not_added_comes_back(project: Path) -> None:
    _git(project, "config", "core.autocrlf", "input")
    for name in ("other", "tool", "notes"):
        (project / name).write_text("mine\n", encoding="utf-8")
    (project / "tool").chmod(0o755)
    _git(project, "add", "other")
    (project / "other").write_bytes(b"mine, newer \xff\r\n")
    (project / "gone").unlink()
    (project / "left").unlink()
    (project / "left").symlink_to("other")
    _git(project, "update-index", "--skip-worktree", "picked")
    _git(project, "update-index", "--assume-unchanged", "moved")
    tip = _git(project / "module", "rev-list", "--all", "--max-count=1").strip()
    _git(project / "module", "checkout", "--quiet", tip)
    (project / "notes.old").touch()
    (project / "drafts").mkdir()
    (project / "drafts/one").write_text("mine\n", encoding="utf-8")
    expected = _state(project)
    before = record_state_before_agent(project)
    assert before is not None

    for name in ("other", "gone"):
        (project / name).write_text("stray\n", encoding="utf-8")
    for name in ("left", "tool"):
        (project / name).unlink()
    (project / "tool").symlink_to("unstaged")
    _git(project / "module", "checkout", "--quiet", "HEAD~1")
    _git(project, "update-index", "--no-skip-worktree", "picked")
    _git(project, "update-index", "--no-assume-unchanged", "moved")
    for name in ("picked", "moved"):
        (project / name).write_text("stray\n", encoding="utf-8")
    _git(project, "add", "-A")
    (project / "notes.old").unlink()
    said: list[str] = []
    sink = logger.add(said.append, level="WARNING")
    try:
        told = put_back_unrequested(project, before, {"conflict"})
    finally:
        logger.remove(sink)

    assert told is not None
    assert told[1:] == ([], [])
    (project / "notes.old").touch()
    assert _state(project) == expected
    assert "worked: ['notes.old']; they are left" in "".join(said)
    assert f"kept in {_kept(project)} for 90 days: `git show {_kept(project)}`" in "".join(said)
    assert (project / "other").read_bytes() == b"mine, newer \xff\r\n"
    assert (project / "tool").read_text(encoding="utf-8") == "mine\n"
    assert (project / "unstaged").read_text(encoding="utf-8") == "unstaged\n"
    assert (project / "notes").read_text(encoding="utf-8") == "mine\n"
    assert str((project / "left").readlink()) == "other"
    assert _git(project / "module", "rev-parse", "HEAD").strip() == tip


_PRIVATE = {
    ".env": 0o600,
    "web/.env": 0o640,
    "cache/one": 0o600,
    "cache/deep/two": 0o700,
    "local": 0o600,
}


def _ignore_private_files(root: Path) -> str:
    exclude = root / ".git/info/exclude"
    rules = exclude.read_text(encoding="utf-8")
    (root / ".gitignore").write_text("/.env\ncache/\n", encoding="utf-8")
    (root / "web").mkdir()
    (root / "web/.gitignore").write_text(".env\n", encoding="utf-8")
    _git(root, "add", ".gitignore", "web/.gitignore")
    _git(root, "commit", "--quiet", "-m", "ignore")
    exclude.write_text(f"{rules}\n/local\n", encoding="utf-8")
    (root / "cache/deep").mkdir(parents=True)
    for name, mode in _PRIVATE.items():
        (root / name).write_text(f"secret of {name}\n", encoding="utf-8")
        (root / name).chmod(mode)
    return rules


def _ignore_nothing_any_more(root: Path, rules: str) -> None:
    (root / ".gitignore").write_text("# nothing\n", encoding="utf-8")
    (root / "web/.gitignore").write_text("# nothing\n", encoding="utf-8")
    (root / ".git/info/exclude").write_text(rules, encoding="utf-8")


def _assert_private_files_are_untouched(root: Path) -> None:
    for name, mode in _PRIVATE.items():
        assert (root / name).read_text(encoding="utf-8") == f"secret of {name}\n"
        assert (root / name).stat().st_mode & 0o777 == mode, name


@pytest.mark.parametrize("scope", [{".gitignore", "web/.gitignore"}, set()])
@pytest.mark.parametrize("staged", [False, True])
def test_what_git_ignored_before_the_agent_is_never_removed_or_kept(
    project: Path, scope: set[str], staged: bool
) -> None:
    rules = _ignore_private_files(project)
    before = record_state_before_agent(project)
    assert before is not None
    _ignore_nothing_any_more(project, rules)
    (project / "web/new").write_text("stray\n", encoding="utf-8")
    if staged:
        _git(project, "add", "--all")
    told: list[str] = []

    sink = logger.add(told.append, level="WARNING")
    try:
        put_back = put_back_unrequested(project, before, scope)
    finally:
        logger.remove(sink)

    assert put_back is not None
    assert put_back[1:] == ([], [])
    _assert_private_files_are_untouched(project)
    assert not (project / "web/new").exists()
    assert not {*_git(project, "ls-files").split()} & {*_PRIVATE}
    kept = _git(project, "ls-tree", "-r", "--name-only", _kept(project))
    assert "files/web/new" in kept
    assert not [name for name in _PRIVATE if f"/{name}\n" in kept]
    assert "git no longer ignores" in "".join(told)
    assert "'local'" in "".join(told).partition("git no longer ignores")[2]


def test_a_secret_that_was_forced_into_the_index_is_only_taken_out_again(project: Path) -> None:
    _ignore_private_files(project)
    before = record_state_before_agent(project)
    assert before is not None
    (project / "other").chmod(0o600)
    _git(project, "add", "--force", ".env")

    assert put_back_unrequested(project, before, set()) == ([".env"], [], [])

    assert _git(project, "diff", "--cached", "--name-only") == ""
    _assert_private_files_are_untouched(project)
    assert _kept(project) == ""


def test_a_mode_comes_back_when_nothing_else_changed(project: Path) -> None:
    for name in ("other", "conflict"):
        (project / name).chmod(0o600)
    before = record_state_before_agent(project)
    assert before is not None
    for name in ("other", "conflict"):
        (project / name).chmod(0o644)

    assert put_back_unrequested(project, before, {"conflict"}) == ([], [], [])

    assert (project / "other").stat().st_mode & 0o777 == 0o600
    assert (project / "conflict").stat().st_mode & 0o777 == 0o644


def test_a_file_that_only_lost_its_ignore_rule_is_named(project: Path) -> None:
    rules = _ignore_private_files(project)
    before = record_state_before_agent(project)
    assert before is not None
    (project / ".git/info/exclude").write_text(rules, encoding="utf-8")
    told: list[str] = []

    sink = logger.add(told.append, level="WARNING")
    try:
        assert put_back_unrequested(project, before, set()) == ([], [], [])
    finally:
        logger.remove(sink)

    assert "git no longer ignores ['local']" in "".join(told)
    _assert_private_files_are_untouched(project)


def test_a_secret_never_reaches_the_commit_or_gits_store(project: Path) -> None:
    rules = _ignore_private_files(project)
    _git(project, "checkout", "--quiet", "-b", "work")
    (project / ".gitignore").write_text("/.env\ncache/\nmine\n", encoding="utf-8")
    _git(project, "commit", "--quiet", "-am", "mine")
    _git(project, "checkout", "--quiet", "-b", "target", "HEAD~1")
    (project / ".gitignore").write_text("/.env\ncache/\ntheirs\n", encoding="utf-8")
    _git(project, "commit", "--quiet", "-am", "theirs")
    _git(project, "checkout", "--quiet", "work")
    _git(project, "rebase", "target", ok=False)

    def _resolve(root: Path, _target: str, stop: RebaseStop) -> bool:
        assert stop.conflicted_files == (".gitignore",)
        _ignore_nothing_any_more(root, rules)
        return True

    assert resolve_rebase_in_progress(project, "target", _resolve) is True

    assert _git(project, "show", "HEAD:.gitignore") == "# nothing\n"
    _assert_private_files_are_untouched(project)
    assert not {*_git(project, "ls-files").split()} & {*_PRIVATE}
    for name in _PRIVATE:
        blob = _git(project, "hash-object", name).strip()
        assert _git(project, "cat-file", "-t", blob, ok=False) == "", name


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("how", ["written over", "written anew", "deleted"])
@pytest.mark.parametrize("mode", [0o600, 0o700, 0o666])
def test_a_file_comes_back_with_exactly_its_mode(
    project: Path, mode: int, how: str, edited: bool
) -> None:
    if mode == 0o700:
        (project / "other").chmod(mode)
        _git(project, "commit", "--quiet", "-am", "a command")
    content = "mine\n" if edited else "other\n"
    (project / "other").write_text(content, encoding="utf-8")
    (project / "other").chmod(mode)
    before = record_state_before_agent(project)
    assert before is not None
    if how != "written over":
        (project / "other").unlink()
    if how != "deleted":
        (project / "other").write_text("stray\n", encoding="utf-8")
        (project / "other").chmod(0o640)

    assert put_back_unrequested(project, before, set()) == (["other"], [], [])

    assert (project / "other").read_text(encoding="utf-8") == content
    assert (project / "other").stat().st_mode & 0o777 == mode
    kept = _git(project, "show", _kept(project))
    assert ("mode 0640: other" in kept) == (how != "deleted")


def test_only_a_folder_in_place_of_a_file_is_removed(project: Path) -> None:
    before = record_state_before_agent(project)
    assert before is not None
    (project / "scratch").mkdir()
    (project / "scratch/data.csv").write_text("1,2\n", encoding="utf-8")
    (project / "other").unlink()
    (project / "other").mkdir()
    (project / "other/work").write_text("kept\n", encoding="utf-8")

    told = put_back_unrequested(project, before, set())

    assert told == (["other", "other/work"], [], [])
    assert (project / "scratch/data.csv").read_text(encoding="utf-8") == "1,2\n"
    assert (project / "other").read_text(encoding="utf-8") == "other\n"
    assert _git(project, "show", f"{_kept(project)}:files/other/work") == "kept\n"


def test_the_conflict_and_ralphs_own_files_are_left_alone(project: Path) -> None:
    (project / ".agent").mkdir(exist_ok=True)
    (project / ".agent/two").write_text("old\n", encoding="utf-8")
    _git(project, "add", "--force", ".agent/two")
    _git(project, "commit", "--quiet", "-m", "agent state")
    before = record_state_before_agent(project)
    assert before is not None
    for name in ("conflict", ".agent/one", ".agent/two"):
        (project / name).write_text("new\n", encoding="utf-8")
    _git(project, "add", "--force", "conflict", ".agent/one")

    assert put_back_unrequested(project, before, {"conflict"}) == ([".agent/one"], [], [])

    assert _git(project, "diff", "--cached", "--name-only") == "conflict\n"
    assert (project / ".agent/one").read_text(encoding="utf-8") == "new\n"
    assert (project / ".agent/two").read_text(encoding="utf-8") == "new\n"


def test_what_the_agent_forced_into_the_index_stays_in_the_folder(project: Path) -> None:
    _ignore_private_files(project)
    before = record_state_before_agent(project)
    assert before is not None
    (project / "logs").mkdir()
    (project / "logs/.env").write_text("new\n", encoding="utf-8")
    (project / ".git/info/exclude").write_text("logs/\n/local\n.agent/\n", encoding="utf-8")
    shutil.copytree(project / "module", project / "nested")
    _git(project, "-c", "advice.addEmbeddedRepo=false", "add", "--force", "logs", "nested")

    assert put_back_unrequested(project, before, set()) == (["logs/.env", "nested"], [], [])

    assert _git(project, "diff", "--cached", "--name-only") == ""
    assert (project / "logs/.env").read_text(encoding="utf-8") == "new\n"
    assert (project / "nested/.git").is_dir()


def test_a_repository_with_long_object_names_is_put_back(tmp_path: Path) -> None:
    _git(tmp_path, "init", "--quiet", "--object-format=sha256")
    before = record_state_before_agent(tmp_path)
    assert before is not None
    (tmp_path / "new").write_text("stray\n", encoding="utf-8")
    _git(tmp_path, "add", "new")

    assert put_back_unrequested(tmp_path, before, set()) == (["new"], [], [])

    assert _git(tmp_path, "ls-files") == ""


def test_only_new_files_that_were_staged_are_taken_out_of_folders(project: Path) -> None:
    (project / ".git/info/exclude").write_text("build/\n", encoding="utf-8")
    for name in ("build/old", "drafts/mine"):
        (project / name).parent.mkdir()
        (project / name).write_text("mine\n", encoding="utf-8")
    before = record_state_before_agent(project)
    assert before is not None
    (project / "src").mkdir()
    (project / "src/new").write_text("stray\n", encoding="utf-8")
    (project / "other").unlink()
    (project / "other").mkdir()
    (project / "other/work").write_text("stray\n", encoding="utf-8")
    _git(project, "add", "--force", "build", "drafts", "src", "other")

    told = put_back_unrequested(project, before, set())

    assert told == (["build/old", "drafts/mine", "other", "other/work", "src/new"], [], [])
    assert (project / "other").read_text(encoding="utf-8") == "other\n"
    assert not (project / "src/new").exists()
    assert (project / "build/old").exists()
    assert (project / "drafts/mine").exists()


def test_nothing_is_put_back_when_it_cannot_be_kept(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _full_disk(*_given: object, **_named: object) -> str:
        raise OSError("no space left")

    before = record_state_before_agent(project)
    assert before is not None
    _change_everything(project)
    changed = _state(project)
    monkeypatch.setattr(state_before_agent, "keep_versions", _full_disk)

    told = put_back_unrequested(project, before, set())

    assert told is not None
    assert told[:2] == ([], [])
    assert {"other", "new", "gone", "module", "unstaged"} <= {*told[2]}
    assert _state(project) == changed


def test_nothing_is_committed_when_a_stray_file_cannot_be_kept(
    paused: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _full_disk(*_given: object, **_named: object) -> str:
        raise OSError("no space left")

    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        _solve(root)
        (root / "notes").write_text("hours of notes\n", encoding="utf-8")
        return True

    monkeypatch.setattr(state_before_agent, "keep_versions", _full_disk)
    head = _git(paused, "rev-parse", "HEAD")
    index, status = _state(paused)

    assert resolve_rebase_in_progress(paused, "target", _resolve) is False

    assert _git(paused, "rev-parse", "HEAD") == head
    assert (paused / "notes").read_text(encoding="utf-8") == "hours of notes\n"
    assert (paused / "conflict").read_text(encoding="utf-8") == "both\n"
    assert _state(paused) == (index, status + "?? notes\n")
    assert _kept(paused) == ""


def test_a_submodule_that_could_not_be_unstaged_is_named(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = record_state_before_agent(project)
    assert before is not None
    tip = _git(project / "module", "rev-list", "--all", "--max-count=1").strip()
    _git(project / "module", "checkout", "--quiet", tip)
    _git(project, "add", "module")
    _git(project / "module", "checkout", "--quiet", "HEAD~1")
    _break_git(monkeypatch, "update-index")

    assert put_back_unrequested(project, before, set()) == ([], [], ["module"])


def _break_git(monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    real = state_before_agent.run_git

    def _run(args: tuple[str, ...], **given: object) -> GitRunResult:
        if args[0] == command:
            raise OSError("no answer")
        return real(args, **given)

    monkeypatch.setattr(state_before_agent, "run_git", _run)


@pytest.mark.parametrize("command", ["status", "update-index"])
def test_nothing_is_committed_when_git_fails_after_the_agent(
    paused: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        _solve(root)
        (root / "other").write_text("stray\n", encoding="utf-8")
        _git(root, "add", "other")
        _break_git(monkeypatch, command)
        return True

    head = _git(paused, "rev-parse", "HEAD")

    assert resolve_rebase_in_progress(paused, "target", _resolve) is False
    assert _git(paused, "rev-parse", "HEAD") == head


def test_a_rebase_the_agent_finished_itself_is_not_set_back(paused: Path) -> None:
    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        _solve(root)
        _git(root, "add", "conflict")
        _git(root, "-c", "core.editor=true", "rebase", "--continue")
        (root / "other").write_text("later\n", encoding="utf-8")
        _git(root, "commit", "--quiet", "-am", "later")
        return True

    resolve_rebase_in_progress(paused, "target", _resolve)

    assert _git(paused, "show", "HEAD:conflict", "HEAD:other") == "both\nlater\n"
    assert _state(paused)[1] == ""


def test_a_stop_the_agent_moved_on_from_is_not_set_back(paused: Path) -> None:
    _git(paused, "rebase", "--abort")
    (paused / "conflict").write_text("the next commit\n", encoding="utf-8")
    (paused / "other").write_text("the next commit\n", encoding="utf-8")
    _git(paused, "commit", "--quiet", "-am", "next")
    _git(paused, "rebase", "target", ok=False)
    asked: list[str] = []

    def _resolve(root: Path, _target: str, stop: RebaseStop) -> bool:
        asked.append(stop.subject)
        _solve(root)
        if len(asked) == 1:
            _git(root, "add", "conflict")
            _git(root, "-c", "core.editor=true", "rebase", "--continue", ok=False)
            asked.append(_git(root, "ls-files", "-s", "other"))
            return False
        return True

    assert resolve_rebase_in_progress(paused, "target", _resolve) is False

    assert _git(paused, "ls-files", "-s", "other") == asked[1]


def test_a_submodule_without_its_git_never_moves_the_project(project: Path) -> None:
    before = record_state_before_agent(project)
    assert before is not None
    branch = _git(project, "symbolic-ref", "HEAD")
    outer = _git(project, "rev-parse", "HEAD").strip()
    shutil.rmtree(project / "module/.git")
    _git(project, "commit", "--quiet", "--allow-empty", "-m", "agent")

    put_back_unrequested(project, replace(before, edited={"module": ("160000", outer)}), set())

    assert _git(project, "symbolic-ref", "HEAD") == branch


@pytest.mark.parametrize(("first", "more"), [(1, True), (9, False)])
def test_no_failing_git_call_is_reported_as_put_back(
    project: Path, monkeypatch: pytest.MonkeyPatch, first: int, more: bool
) -> None:
    (project / "unstaged").write_text("mine\n", encoding="utf-8")
    before = record_state_before_agent(project)
    assert before is not None
    expected = _state(project)
    tip = _git(project / "module", "rev-list", "--all", "--max-count=1").strip()
    real = state_before_agent.run_git
    calls: list[str] = []

    def _fail_once(args: tuple[str, ...], **given: object) -> GitRunResult:
        calls.append(args[0])
        if len(calls) == fails_at:
            raise OSError("no answer")
        return real(args, **given)

    monkeypatch.setattr(state_before_agent, "run_git", _fail_once)
    for failing in range(first, first + 8):
        calls.clear()
        fails_at = failing
        for name in ("other", "new", "unstaged"):
            (project / name).write_text("stray\n", encoding="utf-8")
        _git(project / "module", "checkout", "--quiet", tip)
        _git(project, "add", "other", "new", "module")
        told = put_back_unrequested(project, before, set())
        if len(calls) < failing:
            break
        assert told is None or told[1] or told[2] or _state(project) == expected, calls[-1]
    assert (len(calls) >= failing) is more
    if not more:
        assert told is not None
        assert told[1:] == ([], [])
        assert _state(project) == expected
