from __future__ import annotations

import os
import subprocess
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.git import ignored_local_files
from ralph.git.errors import GitOperationError
from ralph.git.git_run_result import GitRunResult
from ralph.git.ignored_local_files import (
    LocalFileNotSavedError,
    save_before_fast_forward,
    save_ignored_files,
)
from ralph.git.merge import fast_forward_via_worktree, merge_target_into_current, reset_keep
from ralph.git.rebase.rebase import RebaseFailed, rebase_onto
from ralph.git.rebase.rebase_success import RebaseSuccess
from ralph.git.saved_local_files import name_saved_files
from ralph.pipeline import auto_integrate_catchup, auto_integrate_ff
from ralph.pipeline.auto_integrate_catchup import (
    CATCHUP_FAST_FORWARDED,
    CATCHUP_IGNORED_FILE_WAITS,
    AgentPhaseActivity,
    attempt_catchup_fast_forward,
)
from ralph.pipeline.auto_integrate_ff import fast_forward_target
from ralph.pipeline.auto_integrate_remote_sync import reconcile_remote_publication
from ralph.pipeline.integration_ladder import default_git_plumbing
from ralph.pipeline.resolution_outcome import ResolvedOutcome, RetryLaterOutcome
from ralph.pipeline.state import PipelineState
from ralph.project_policy.cli_integration import LoadResult, run_project_policy_readiness
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_an_ignored_repository_waits_until_it_is_moved": (
        "the warning no longer says that new commits are not pushed until the folder is moved, "
        "because they now reach the remote while the local branch waits; "
        "tests/test_a_landing_is_pushed_past_a_blocked_checkout.py pins that"
    ),
    "test_a_landing_saves_the_file_again_after_it_cleared_the_checkout": (
        "the version the user overwrote is no longer kept: the update that saved it was refused "
        "and replaced nothing, and one copy for each refused attempt filled the disk; the version "
        "that the landing does replace is still saved"
    ),
}

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_MINE = "TOKEN=only-here\n"
_LANDED = "TOKEN=example\n"


class _Repo:
    def __init__(self, base: Path) -> None:
        self.root = base / "project"
        self.root.mkdir()
        self.git("init", "-qb", "main")
        self.git("config", "user.name", "Ralph Test")
        self.git("config", "user.email", "test@ralph.internal")
        self.write("base.txt", "base\n")
        self.commit("base")
        self.git("branch", "feature")

    def git(self, *args: str, at: Path | None = None) -> str:
        done = subprocess.run(
            ["git", *args],
            cwd=at or self.root,
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
        return done.stdout.strip()

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def text(self, name: str) -> str:
        return (self.root / name).read_text(encoding="utf-8")

    def commit(self, message: str) -> None:
        self.git("add", "-A", "-f")
        self.git("commit", "-qm", message)

    def ignore(self, *patterns: str) -> None:
        exclude = self.root / ".git" / "info" / "exclude"
        exclude.write_text("".join(f"{pattern}\n" for pattern in patterns), encoding="utf-8")

    def land(self, name: str, text: str = _LANDED) -> None:
        self.write(name, text)
        self.commit(f"landed {name}")
        self.git("checkout", "-q", "feature")

    @property
    def store(self) -> Path:
        return self.root / ".git" / "ralph-saved-files"

    def saved(self, name: str) -> list[Path]:
        return sorted(self.store.glob(f"*/{name}"))

    def tick(self) -> str:
        config = UnifiedConfig.model_validate(
            {
                "general": {
                    "auto_integrate_enabled": True,
                    "auto_integrate_remote_enabled": False,
                    "auto_integrate_target": "main",
                }
            }
        )
        return attempt_catchup_fast_forward(config, self.root, agent_phases=AgentPhaseActivity())


@pytest.fixture
def repo(tmp_path: Path) -> _Repo:
    return _Repo(tmp_path)


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    said: list[str] = []
    sink = logger.add(lambda message: said.append(str(message)), level="WARNING")
    yield said
    logger.remove(sink)


def _ignored_env(repo: _Repo) -> None:
    repo.land(".env")
    repo.ignore(".env")
    repo.write(".env", _MINE)


def _merge(repo: _Repo) -> object:
    return merge_target_into_current(repo.root, "main").outcome == "success"


def _rebase(repo: _Repo) -> object:
    return isinstance(rebase_onto("main", repo_root=repo.root), RebaseSuccess)


def _reset(repo: _Repo) -> object:
    reset_keep(repo.root, repo.git("rev-parse", "main"))
    return True


_WAYS: dict[str, Callable[[_Repo], object]] = {
    "catch-up": lambda repo: repo.tick() == CATCHUP_FAST_FORWARDED,
    "merge": _merge,
    "rebase": _rebase,
    "reset": _reset,
}


@pytest.mark.parametrize("way", sorted(_WAYS))
def test_the_users_version_is_saved_and_the_update_goes_on(
    repo: _Repo, warnings: list[str], way: str
) -> None:
    _ignored_env(repo)
    (repo.root / ".env").chmod(0o600)

    assert _WAYS[way](repo)

    (copy,) = repo.saved(".env")
    assert repo.text(".env") == _LANDED
    assert copy.read_text(encoding="utf-8") == _MINE
    assert copy.stat().st_mode & 0o777 == 0o600
    assert repo.store.stat().st_mode & 0o777 == 0o700
    said = "".join(warnings)
    assert said.count(str(copy)) == 2
    assert "only-here" not in said


def _landing_with_env(repo: _Repo, worktree: Path) -> str:
    repo.git("worktree", "add", "-q", str(worktree), "feature")
    (worktree / ".env").write_text(_LANDED, encoding="utf-8")
    repo.git("add", "-f", ".env", at=worktree)
    repo.git("commit", "-qm", "adds .env", at=worktree)
    repo.ignore(".env")
    repo.write(".env", _MINE)
    return repo.git("rev-parse", "feature")


def test_a_landing_saves_the_file_in_the_main_checkout(repo: _Repo, tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    tip = _landing_with_env(repo, worktree)

    assert isinstance(fast_forward_target(worktree, "main", tip), ResolvedOutcome)

    assert repo.git("rev-parse", "main") == tip
    assert repo.text(".env") == _LANDED
    assert [copy.read_text(encoding="utf-8") for copy in repo.saved(".env")] == [_MINE]


def test_a_landing_saves_the_file_again_after_it_cleared_the_checkout(
    repo: _Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path / "worktree"
    _landing_with_env(repo, worktree)
    (worktree / "base.txt").write_text("landed\n", encoding="utf-8")
    repo.git("commit", "-qam", "changes base", at=worktree)
    tip = repo.git("rev-parse", "feature")
    repo.write("base.txt", "edited by the user\n")
    clear = auto_integrate_ff.reclaim_dirty_target_worktree

    def _clear_while_the_user_writes(root: Path, target: str) -> object:
        repo.write(".env", "TOKEN=newer\n")
        return clear(root, target)

    monkeypatch.setattr(
        auto_integrate_ff, "reclaim_dirty_target_worktree", _clear_while_the_user_writes
    )

    assert isinstance(fast_forward_target(worktree, "main", tip), ResolvedOutcome)

    assert repo.text(".env") == _LANDED
    saved = {copy.read_text(encoding="utf-8") for copy in repo.saved(".env")}
    assert saved == {"TOKEN=newer\n"}


def test_the_catchup_saves_a_file_that_appears_after_its_own_check(
    repo: _Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.land(".env")
    repo.ignore(".env")
    find = auto_integrate_catchup.find_local_copies

    def _the_user_writes_after_the_check(root: Path, current: str, target: str) -> object:
        found = find(root, current, target)
        repo.write(".env", _MINE)
        return found

    monkeypatch.setattr(
        auto_integrate_catchup, "find_local_copies", _the_user_writes_after_the_check
    )

    assert repo.tick() == CATCHUP_FAST_FORWARDED

    assert repo.text(".env") == _LANDED
    assert [copy.read_text(encoding="utf-8") for copy in repo.saved(".env")] == [_MINE]


def test_a_landing_waits_when_the_file_cannot_be_saved(repo: _Repo, tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    tip = _landing_with_env(repo, worktree)
    repo.write("base.txt", "edited by the user\n")
    repo.store.write_text("in the way", encoding="utf-8")
    before = repo.git("rev-parse", "main")

    outcome = fast_forward_target(worktree, "main", tip)

    assert isinstance(outcome, RetryLaterOutcome)
    assert repo.git("rev-parse", "main") == before
    assert repo.text(".env") == _MINE
    assert repo.text("base.txt") == "edited by the user\n"


def test_an_update_waits_until_the_file_can_be_saved(repo: _Repo) -> None:
    _ignored_env(repo)
    repo.store.write_text("in the way", encoding="utf-8")
    before = repo.git("rev-parse", "HEAD")

    assert repo.tick() == CATCHUP_IGNORED_FILE_WAITS
    failed = rebase_onto("main", repo_root=repo.root)
    assert isinstance(failed, RebaseFailed)
    assert "could not be saved" in str(failed.kind.metadata["reason"])
    assert "could not be saved" in str(merge_target_into_current(repo.root, "main").reason)
    with pytest.raises(GitOperationError, match="could not be saved"):
        reset_keep(repo.root, "main")
    assert repo.text(".env") == _MINE
    assert repo.git("rev-parse", "HEAD") == before

    repo.store.unlink()
    assert repo.tick() == CATCHUP_FAST_FORWARDED
    assert len(repo.saved(".env")) == 1


def test_a_whole_ignored_folder_is_saved_before_a_file_takes_its_place(repo: _Repo) -> None:
    repo.land("cache")
    repo.ignore("cache")
    repo.write("cache/a", _MINE)
    repo.write("cache/deep/b", _MINE)

    assert repo.tick() == CATCHUP_FAST_FORWARDED

    assert repo.text("cache") == _LANDED
    assert len(repo.saved("cache/a")) == len(repo.saved("cache/deep/b")) == 1


def _many_long_paths(repo: _Repo) -> list[str]:
    depth = 3 if os.pathconf(repo.root, "PC_PATH_MAX") == 1024 else 9
    folder = "/".join(["cache", *["d" * 200] * depth])
    (repo.root / folder).mkdir(parents=True, exist_ok=True)
    names = [f"{folder}/{number}" for number in range(1300 * 9 // depth)]
    for name in names:
        (repo.root / name).write_text(_MINE, encoding="utf-8")
    return names


def test_a_folder_with_more_names_than_one_command_can_take_is_saved(repo: _Repo) -> None:
    repo.land("cache")
    repo.ignore("cache")
    names = _many_long_paths(repo)

    assert repo.tick() == CATCHUP_FAST_FORWARDED

    assert repo.text("cache") == _LANDED
    assert all(len(repo.saved(name)) == 1 for name in (names[0], names[-1]))


def test_many_files_that_the_commit_has_too_need_no_copy(repo: _Repo) -> None:
    _many_long_paths(repo)
    repo.commit("landed cache")
    repo.git("checkout", "-q", "feature")
    repo.ignore("cache")
    names = _many_long_paths(repo)

    assert repo.tick() == CATCHUP_FAST_FORWARDED

    assert repo.text(names[-1]) == _MINE
    assert not repo.store.exists()


def test_a_file_is_saved_before_a_folder_takes_its_place(repo: _Repo) -> None:
    repo.land("conf/settings")
    repo.ignore("conf")
    repo.write("conf", _MINE)

    assert repo.tick() == CATCHUP_FAST_FORWARDED
    assert [copy.read_text(encoding="utf-8") for copy in repo.saved("conf")] == [_MINE]


def test_a_link_is_saved_as_a_link(repo: _Repo, tmp_path: Path, warnings: list[str]) -> None:
    secret = tmp_path / "secret"
    secret.write_text(_LANDED, encoding="utf-8")
    repo.land(".env")
    repo.ignore(".env")
    (repo.root / ".env").symlink_to(secret)

    assert repo.tick() == CATCHUP_FAST_FORWARDED

    (copy,) = repo.saved(".env")
    assert copy.readlink() == secret
    assert secret.read_text(encoding="utf-8") == _LANDED
    assert len(warnings) == 1


def test_a_rebase_saves_a_file_that_own_commits_add_and_remove(repo: _Repo) -> None:
    repo.land("other.txt")
    repo.write(".env", _LANDED)
    repo.commit("adds .env")
    repo.git("rm", "-q", ".env")
    repo.git("commit", "-qm", "removes .env")
    repo.ignore(".env")
    repo.write(".env", _MINE)

    assert _rebase(repo)
    assert [copy.read_text(encoding="utf-8") for copy in repo.saved(".env")] == [_MINE]


def test_a_file_in_an_ignored_repository_is_saved(repo: _Repo) -> None:
    repo.land("tool/f")
    repo.ignore("tool")
    (repo.root / "tool").mkdir()
    repo.git("init", "-q", at=repo.root / "tool")
    repo.write("tool/f", _MINE)

    assert repo.tick() == CATCHUP_FAST_FORWARDED
    assert len(repo.saved("tool/f")) == 1


def test_an_update_waits_when_git_does_not_answer(repo: _Repo, warnings: list[str]) -> None:
    assert "git did not say" in save_ignored_files(repo.root, "no-such-commit")
    assert "git did not say" in "".join(warnings)


def test_a_file_that_appears_just_before_the_move_waits_too(
    repo: _Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.land("tool")

    def _cannot_be_saved(_root: Path, _commit: str) -> bool:
        raise LocalFileNotSavedError("disk full")

    monkeypatch.setattr(auto_integrate_catchup, "fast_forward_via_worktree", _cannot_be_saved)

    assert repo.tick() == CATCHUP_IGNORED_FILE_WAITS


def test_an_ignored_repository_waits_until_it_is_moved(
    repo: _Repo, tmp_path: Path, warnings: list[str]
) -> None:
    repo.land("tool")
    repo.ignore("tool")
    (repo.root / "tool").mkdir()
    repo.git("init", "-q", at=repo.root / "tool")
    repo.write("tool/f", _MINE)

    assert [repo.tick(), repo.tick()] == [CATCHUP_IGNORED_FILE_WAITS] * 2
    assert repo.text("tool/f") == _MINE
    (said,) = warnings
    assert str(repo.root / "tool") in said
    assert "is a git repository of its own" in said
    assert "Move or remove the folder" in said

    (repo.root / "tool").rename(tmp_path / "moved")
    assert repo.tick() == CATCHUP_FAST_FORWARDED
    assert repo.text("tool") == _LANDED

    repo.git("reset", "-q", "--hard", "HEAD~1")
    (tmp_path / "moved").rename(repo.root / "tool")
    assert repo.tick() == CATCHUP_IGNORED_FILE_WAITS
    assert len(warnings) == 2


def test_a_push_goes_on_while_a_folder_blocks_the_update(repo: _Repo, tmp_path: Path) -> None:
    origin = tmp_path / "origin.git"
    repo.git("init", "-q", "--bare", str(origin))
    repo.git("push", "-q", str(origin), "main")
    repo.land("tool")
    repo.ignore("tool")
    (repo.root / "tool").mkdir()
    repo.git("init", "-q", at=repo.root / "tool")
    repo.git("remote", "add", "origin", str(origin))
    config = UnifiedConfig.model_validate(
        {
            "general": {
                "auto_integrate_enabled": True,
                "auto_integrate_remote_enabled": True,
                "auto_integrate_target": "main",
            }
        }
    )

    assert repo.tick() == CATCHUP_IGNORED_FILE_WAITS
    reconcile_remote_publication(config, repo.root, "main")

    assert repo.git("rev-parse", "main", at=origin) == repo.git("rev-parse", "main")


@pytest.mark.parametrize(
    ("name", "text"), [(".env", _LANDED), (".agent/state.txt", _MINE), ("other.log", _MINE)]
)
def test_nothing_is_saved_or_said_without_a_loss(
    repo: _Repo, warnings: list[str], name: str, text: str
) -> None:
    if name == "other.log":
        repo.land(".env")
    else:
        repo.land(name)
    repo.ignore(".env", ".agent", "*.log")
    repo.write(name, text)

    assert repo.tick() == CATCHUP_FAST_FORWARDED
    assert not repo.store.exists()
    assert warnings == []


def test_a_second_try_neither_saves_nor_warns_again(repo: _Repo, warnings: list[str]) -> None:
    _ignored_env(repo)

    assert save_ignored_files(repo.root, "main") == ""
    assert save_ignored_files(repo.root, "main") == ""

    assert len(repo.saved(".env")) == 1
    assert len(warnings) == 1


def test_the_last_resort_saves_the_file_before_its_reset(repo: _Repo) -> None:
    _ignored_env(repo)

    assert default_git_plumbing().reset_hard(repo.root, repo.git("rev-parse", "main"))

    assert repo.text(".env") == _LANDED
    assert [copy.read_text(encoding="utf-8") for copy in repo.saved(".env")] == [_MINE]


def test_the_last_resort_does_not_reset_when_the_file_cannot_be_saved(repo: _Repo) -> None:
    _ignored_env(repo)
    repo.store.write_text("in the way", encoding="utf-8")

    assert not default_git_plumbing().reset_hard(repo.root, repo.git("rev-parse", "main"))

    assert repo.text(".env") == _MINE


def test_saving_the_same_file_again_keeps_the_copy_longer(repo: _Repo) -> None:
    _ignored_env(repo)
    assert save_ignored_files(repo.root, "main") == ""
    (folder,) = repo.store.iterdir()
    then = folder.stat().st_mtime
    os.utime(folder, (then, then - timedelta(days=89).total_seconds()))

    assert save_ignored_files(repo.root, "main") == ""

    assert folder.stat().st_mtime >= then


def test_a_run_start_names_saved_files(repo: _Repo, warnings: list[str]) -> None:
    _ignored_env(repo)
    assert repo.tick() == CATCHUP_FAST_FORWARDED
    warnings.clear()

    run_project_policy_readiness(
        load_result=LoadResult(
            config=UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}}),
            workspace_scope=WorkspaceScope(repo.root),
            initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="names-saved-files",
        ),
        display_context=make_display_context(),
        workspace_factory=MemoryWorkspace,
        emit_factory=lambda _line: None,
        is_tty=lambda: False,
        catchup_factory=lambda _config, _root: None,
    )

    assert any("1 saved local file(s)" in line for line in warnings)


def test_a_start_names_saved_files_and_deletes_them_after_ninety_days(
    repo: _Repo, warnings: list[str]
) -> None:
    _ignored_env(repo)
    assert repo.tick() == CATCHUP_FAST_FORWARDED
    (folder,) = repo.store.iterdir()
    warnings.clear()

    name_saved_files(repo.root)
    (line,) = warnings
    assert "1 saved local file(s)" in line
    assert str(repo.store) in line

    then = folder.stat().st_mtime
    almost, over = timedelta(days=89), timedelta(days=91)
    os.utime(folder, (then, then - almost.total_seconds()))
    name_saved_files(repo.root)
    assert folder.exists()

    os.utime(folder, (then, then - over.total_seconds()))
    warnings.clear()
    name_saved_files(repo.root)
    assert not folder.exists()
    assert warnings == []


def _feature_with(repo: _Repo, *names: str) -> str:
    repo.git("checkout", "-q", "feature")
    for name in names:
        repo.write(name, _LANDED)
    repo.commit("adds local files")
    tip = repo.git("rev-parse", "HEAD")
    repo.git("checkout", "-q", "main")
    repo.ignore(*names)
    for name in names:
        repo.write(name, _MINE)
    return tip


def test_a_copy_that_another_update_relies_on_is_not_dropped(repo: _Repo) -> None:
    tip = _feature_with(repo, ".env")
    refused = save_before_fast_forward(repo.root, tip)
    assert refused is not None
    assert save_ignored_files(repo.root, tip) == ""

    refused.drop()

    assert [copy.read_text(encoding="utf-8") for copy in repo.saved(".env")] == [_MINE]
    assert len(list(repo.store.iterdir())) == 1


@pytest.mark.parametrize("found", [_LANDED, "TOKEN=exa", None])
def test_a_copy_stays_when_git_failed_after_it_touched_the_file(
    repo: _Repo, found: str | None
) -> None:
    saved = save_before_fast_forward(repo.root, _feature_with(repo, ".env"))
    assert saved is not None
    (repo.root / ".env").unlink()
    if found is not None:
        repo.write(".env", found)

    saved.drop_unless_replaced()

    assert [copy.read_text(encoding="utf-8") for copy in repo.saved(".env")] == [_MINE]


def test_git_failing_before_it_touches_a_file_leaves_no_copy(repo: _Repo) -> None:
    tip = _feature_with(repo, ".env")
    repo.git("commit", "-q", "--allow-empty", "-m", "own")

    assert not fast_forward_via_worktree(repo.root, tip)

    assert repo.text(".env") == _MINE
    assert list(repo.store.iterdir()) == []


def test_a_file_that_cannot_be_saved_leaves_no_copy_of_the_others(repo: _Repo) -> None:
    tip = _feature_with(repo, "a.env", "b.env")
    (repo.root / "b.env").chmod(0)

    with pytest.raises(LocalFileNotSavedError, match=r"b\.env"):
        fast_forward_via_worktree(repo.root, tip)

    assert repo.text("a.env") == _MINE
    assert list(repo.store.iterdir()) == []


def test_an_update_that_stashes_edits_by_itself_still_runs(repo: _Repo) -> None:
    repo.git("checkout", "-q", "feature")
    repo.write("base.txt", "one\nbase\n")
    repo.commit("changes base")
    repo.git("checkout", "-q", "main")
    tip = _feature_with(repo, ".env")
    repo.git("config", "merge.autoStash", "true")
    repo.write("base.txt", "one\nbase\n")

    assert fast_forward_via_worktree(repo.root, tip)

    assert repo.text(".env") == _LANDED
    assert [copy.read_text(encoding="utf-8") for copy in repo.saved(".env")] == [_MINE]


@pytest.mark.parametrize("edit", ["deleted", "already staged", "only touched"])
def test_an_edit_that_git_accepts_does_not_hold_the_update_up(repo: _Repo, edit: str) -> None:
    repo.git("checkout", "-q", "feature")
    repo.write("base.txt", "new\n")
    repo.commit("changes base")
    repo.git("checkout", "-q", "main")
    tip = _feature_with(repo, ".env")
    if edit == "deleted":
        (repo.root / "base.txt").unlink()
    elif edit == "only touched":
        os.utime(repo.root / "base.txt", (1, 1))
    else:
        repo.write("base.txt", "new\n")
        repo.git("add", "base.txt")

    assert fast_forward_via_worktree(repo.root, tip)

    assert repo.git("rev-parse", "main") == tip


@pytest.mark.parametrize("obstacle", ["edited", "untracked"])
def test_nothing_is_copied_for_an_update_that_git_would_refuse(repo: _Repo, obstacle: str) -> None:
    repo.git("checkout", "-q", "feature")
    repo.write("base.txt", "new\n")
    repo.write("more.txt", "new\n")
    repo.commit("changes base")
    repo.git("checkout", "-q", "main")
    tip = _feature_with(repo, ".env")
    repo.write("base.txt" if obstacle == "edited" else "more.txt", "mine\n")

    assert save_before_fast_forward(repo.root, tip) is None

    assert not repo.store.exists()


def test_a_file_that_is_no_longer_tracked_does_not_hold_the_update_up(repo: _Repo) -> None:
    repo.write("notes.txt", "notes\n")
    repo.commit("adds notes")
    repo.git("branch", "-f", "feature")
    tip = _feature_with(repo, ".env")
    repo.git("rm", "-q", "--cached", "notes.txt")

    assert fast_forward_via_worktree(repo.root, tip)

    assert repo.git("rev-parse", "main") == tip
    assert repo.text("notes.txt") == "notes\n"
    assert [copy.read_text(encoding="utf-8") for copy in repo.saved(".env")] == [_MINE]


def test_an_update_waits_when_the_trial_run_gives_no_answer(
    repo: _Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.write("notes.txt", "notes\n")
    repo.commit("adds notes")
    repo.git("branch", "-f", "feature")
    tip = _feature_with(repo, ".env")
    repo.git("rm", "-q", "--cached", "notes.txt")
    monkeypatch.setattr(
        ignored_local_files,
        "run_git",
        lambda *_args, **_options: GitRunResult(("git",), 124, "", "timed out"),
    )

    assert not fast_forward_via_worktree(repo.root, tip)

    assert repo.text(".env") == _MINE
    assert not repo.store.exists()
