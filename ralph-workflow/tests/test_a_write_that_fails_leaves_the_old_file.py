from __future__ import annotations

import errno
import os
import resource
import shutil
import signal
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from watchdog.events import FileCreatedEvent, FileMovedEvent

from ralph.agents.invoke import WorkspaceMonitor, WorkspaceWatchSeams
from ralph.cli.commands import commit
from ralph.config.bootstrap import auto_seed_default_git_exclude
from ralph.git import write_leftovers
from ralph.git.proposal_seal import diff_tree, seal_pending
from ralph.git.run_start_files import start_run_baseline
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import PathFileBackend
from ralph.mcp.tools.coordination import ToolError
from ralph.mcp.tools.workspace import (
    WORKSPACE_EDIT_CAPABILITY,
    WORKSPACE_WRITE_EPHEMERAL_CAPABILITY,
    WORKSPACE_WRITE_TRACKED_CAPABILITY,
    handle_append_file,
    handle_edit_file,
    handle_write_file,
)
from ralph.workspace import FsWorkspace
from ralph.workspace.awareness import awareness_for_workspace, release_workspace_awareness
from tests.mock_session import MockSession

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_OLD = "x = 'old'\n"


class _BrokenDisk(PathFileBackend):
    def __init__(self, cause: int = errno.ENOSPC, *, takes_bytes: bool = True) -> None:
        self._cause = cause
        self._takes_bytes = takes_bytes

    def write_text(self, path: Path, content: str, *, encoding: str = "utf-8") -> None:
        path.write_text(content[: len(content) // 2], encoding=encoding)
        raise OSError(self._cause, os.strerror(self._cause))

    def write_bytes(self, path: Path, content: bytes) -> None:
        if not self._takes_bytes:
            raise OSError(self._cause, os.strerror(self._cause))
        super().write_bytes(path, content)


class _Killed(BaseException):
    pass


class _KilledWhileWriting(PathFileBackend):
    def write_text(self, path: Path, content: str, *, encoding: str = "utf-8") -> None:
        path.write_text(content[: len(content) // 2], encoding=encoding)
        raise _Killed

    def unlink(self, path: Path, *, missing_ok: bool = False) -> None:
        raise _Killed


def _tools(workspace: FsWorkspace) -> dict[str, Callable[[], object]]:
    session = MockSession(
        WORKSPACE_EDIT_CAPABILITY,
        WORKSPACE_WRITE_TRACKED_CAPABILITY,
        WORKSPACE_WRITE_EPHEMERAL_CAPABILITY,
    )
    return {
        "write_file": lambda: handle_write_file(
            session, workspace, {"path": "app.py", "content": "y = 'new'\n"}
        ),
        "edit_file": lambda: handle_edit_file(
            session,
            workspace,
            {"path": "app.py", "edits": [{"oldText": "old", "newText": "new"}]},
        ),
        "append_file": lambda: handle_append_file(
            session, workspace, {"path": "app.py", "content": "y = 'new'\n"}
        ),
    }


@pytest.fixture
def source(tmp_path: Path) -> Path:
    file = tmp_path / "app.py"
    file.write_text(_OLD)
    return file


def _fill_the_disk_after(
    monkeypatch: pytest.MonkeyPatch, room: int, cause: int = errno.ENOSPC
) -> None:
    write = os.write
    left = [room]

    def limited(descriptor: int, data: memoryview) -> int:
        if not left[0]:
            raise OSError(cause, os.strerror(cause))
        done = write(descriptor, data[: left[0]])
        left[0] -= done
        return done

    monkeypatch.setattr(os, "write", limited)


@pytest.mark.parametrize("tool", ["write_file", "edit_file", "append_file"])
@pytest.mark.parametrize(
    ("cause", "said"),
    [
        (errno.ENOSPC, "bytes are free"),
        (errno.EDQUOT, "The disk quota is used up"),
        (errno.EFBIG, "File too large"),
        (errno.EIO, "Input/output error"),
    ],
)
def test_a_failed_write_leaves_the_file_and_tells_the_agent(
    tool: str, cause: int, said: str, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fill_the_disk_after(monkeypatch, 4, cause)
    tools = _tools(FsWorkspace(source.parent, backend=_BrokenDisk(cause)))

    with pytest.raises(ToolError) as refusal:
        tools[tool]()

    assert source.read_text() == _OLD
    assert said in str(refusal.value)
    assert "The file is unchanged." in str(refusal.value)
    assert list(source.parent.iterdir()) == [source]


def test_a_new_file_is_not_left_half_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fill_the_disk_after(monkeypatch, 4)
    workspace = FsWorkspace(tmp_path, backend=_BrokenDisk())

    for write in (workspace.write, workspace.append):
        with pytest.raises(OSError, match="The file was not created"):
            write("new.py", _OLD)

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("tool", ["write_file", "edit_file"])
def test_a_kill_in_the_middle_leaves_the_file_and_the_rest_is_removed_later(
    tool: str, source: Path, tmp_git_repo: Path
) -> None:
    source = source.rename(tmp_git_repo / "app.py")
    with pytest.raises(_Killed):
        _tools(FsWorkspace(tmp_git_repo, backend=_KilledWhileWriting()))[tool]()

    assert source.read_text() == _OLD
    [rest] = tmp_git_repo.glob(".ralph-write.*")
    started = rest.stat().st_mtime
    assert write_leftovers.remove_write_leftovers(tmp_git_repo, now=lambda: started + 60) == 0
    assert write_leftovers.remove_write_leftovers(tmp_git_repo, now=lambda: started + 7200) == 1
    assert not rest.exists()


def test_the_mode_and_a_link_stay(source: Path) -> None:
    source.chmod(0o751)
    link = source.with_name("link.py")
    link.symlink_to(source.name)

    FsWorkspace(source.parent).write("link.py", "new")

    assert link.is_symlink()
    assert source.read_text() == "new"
    assert source.stat().st_mode & 0o777 == 0o751


def _second_name(source: Path) -> None:
    source.with_name("same.py").hardlink_to(source)


def _closed_folder(source: Path) -> None:
    source.parent.chmod(0o555)


@pytest.mark.parametrize("arrange", [_second_name, _closed_folder])
def test_a_file_that_cannot_be_swapped_is_written_in_place(
    arrange: Callable[[Path], None], source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arrange(source)
    number = source.stat().st_ino
    workspace = FsWorkspace(source.parent)
    try:
        workspace.write("app.py", "new")
        assert (source.read_text(), source.stat().st_ino) == ("new", number)

        monkeypatch.setattr(shutil, "disk_usage", lambda _folder: SimpleNamespace(free=2))
        with pytest.raises(OSError, match=r"2 bytes are free .* The file is unchanged"):
            workspace.write("app.py", "longer")
        assert source.read_text() == "new"
    finally:
        source.parent.chmod(0o755)


@pytest.mark.parametrize(
    ("takes_bytes", "said"),
    [(True, "The file is unchanged"), (False, "The file is damaged")],
)
def test_a_write_in_place_that_fails_puts_the_old_content_back_or_says_so(
    source: Path, *, takes_bytes: bool, said: str
) -> None:
    _second_name(source)
    workspace = FsWorkspace(source.parent, backend=_BrokenDisk(errno.EIO, takes_bytes=takes_bytes))

    with pytest.raises(OSError, match=f"Input/output error. {said}"):
        workspace.write("app.py", "y = 'new'\n")

    assert (source.read_text() == _OLD) is takes_bytes


@pytest.mark.parametrize("tool", ["write", "append"])
def test_a_full_disk_while_a_folder_is_made_is_named_as_such(
    tool: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(os, "mkdir", full)
    write = {"write": FsWorkspace(tmp_path).write, "append": FsWorkspace(tmp_path).append}[tool]

    with pytest.raises(
        OSError, match=r"not enough disk space\. [\d,]+ bytes are free .* The file was not created"
    ) as caught:
        write("new/folder/app.py", "new")

    assert caught.value.errno == errno.ENOSPC


def test_a_file_that_cannot_be_read_is_unchanged_when_there_is_no_room(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _second_name(source)
    source.chmod(0o200)
    monkeypatch.setattr(shutil, "disk_usage", lambda _folder: SimpleNamespace(free=2))

    with pytest.raises(OSError, match="The file is unchanged"):
        FsWorkspace(source.parent).write("app.py", "longer")


def test_a_file_system_that_cannot_swap_is_written_in_place(source: Path) -> None:
    class NoSwap(PathFileBackend):
        def replace(self, source: Path, target: Path) -> None:
            raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))

    FsWorkspace(source.parent, backend=NoSwap()).write("app.py", "new")

    assert source.read_text() == "new"
    assert [file.name for file in source.parent.iterdir()] == ["app.py"]


def test_a_file_size_limit_does_not_cost_the_old_content(source: Path) -> None:
    before = "x = 1\n" * 800
    source.write_text(before)
    workspace = FsWorkspace(source.parent)
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (8000, limits[1]))
    try:
        for write in (workspace.write, workspace.append):
            with pytest.raises(OSError, match=r"File too large\. The file is unchanged"):
                write("app.py", "y = 2\n" * 4000)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
        signal.signal(signal.SIGXFSZ, handler)

    assert source.read_text() == before


def test_a_read_only_file_is_still_refused(source: Path) -> None:
    source.chmod(0o444)

    with pytest.raises(PermissionError):
        FsWorkspace(source.parent).write("app.py", "new")

    assert source.read_text() == _OLD


def _leave_a_staging_file(root: Path) -> None:
    with pytest.raises(_Killed):
        FsWorkspace(root, backend=_KilledWhileWriting()).write("src/new.py", _OLD)
    assert list(root.glob("src/.ralph-write.*"))
    (root / "src" / "work.py").write_text(_OLD)


def _git(root: Path, *args: str) -> list[str]:
    return run_git(args, cwd=root, label="git-test").stdout.split()


@pytest.mark.parametrize("untracked", ["normal", "no"])
def test_git_and_the_commit_review_do_not_see_a_staging_file(
    untracked: str, tmp_git_repo: Path
) -> None:
    _git(tmp_git_repo, "config", "status.showUntrackedFiles", untracked)
    auto_seed_default_git_exclude(tmp_git_repo)
    start_run_baseline(tmp_git_repo)
    _leave_a_staging_file(tmp_git_repo)

    assert _git(tmp_git_repo, "status", "--porcelain", "-uall") == ["??", "src/work.py"]
    seal = seal_pending(tmp_git_repo, "run", 1)
    assert [entry.path for entry in diff_tree(tmp_git_repo, seal.ref)] == ["src/work.py"]


def test_generate_commit_leaves_a_staging_file_out(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    FsWorkspace(tmp_git_repo).write("src/known.py", _OLD)
    _git(tmp_git_repo, "add", "src/known.py")
    _leave_a_staging_file(tmp_git_repo)
    seen: list[str] = []

    def write_the_message(**kwargs: object) -> commit.CommitAgentResult:
        seen.append(str(kwargs["diff"]))
        return commit.CommitAgentResult(message="feat: work")

    monkeypatch.chdir(tmp_git_repo)
    monkeypatch.setattr(commit, "run_commit_plumbing", write_the_message)
    monkeypatch.setattr(commit, "read_commit_message_artifact", lambda _root: "feat: work")
    monkeypatch.setattr(commit, "commit_receipt_matches_changed_files", lambda *_args: True)

    assert commit.commit_plumbing(options=commit.CommitPlumbingOptions(generate_commit=True)) == 0

    assert "work.py" in seen[0]
    assert ".ralph-write" not in seen[0]
    committed = _git(tmp_git_repo, "show", "--name-only", "--format=", "HEAD")
    assert "src/work.py" in committed
    assert not [name for name in committed if ".ralph-write" in name]


def test_generate_commit_does_not_make_a_folder_look_like_a_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(commit, "find_repo_root", lambda: tmp_path)
    monkeypatch.setattr(commit, "stage_commit_changes_safely", lambda _root: None)
    monkeypatch.setattr(commit, "working_tree_diff", lambda _root: "+x = 1")
    monkeypatch.setattr(
        commit,
        "run_commit_plumbing",
        lambda **_kwargs: commit.CommitAgentResult(message="feat: work"),
    )

    commit.commit_plumbing(options=commit.CommitPlumbingOptions(generate_commit_msg=True))

    assert not (tmp_path / ".git").exists()


class _Observer:
    def __init__(self) -> None:
        self.handlers: list[object] = []

    def schedule(self, event_handler: object, path: str, **kwargs: object) -> None:
        del path, kwargs
        self.handlers.append(event_handler)

    def start(self) -> None:
        return

    def stop(self) -> None:
        return

    def join(self, timeout: float | None = None) -> None:
        del timeout


def test_the_watcher_reports_the_file_and_not_the_staging_file(tmp_path: Path) -> None:
    observer = _Observer()
    monitor = WorkspaceMonitor(
        tmp_path,
        seams=WorkspaceWatchSeams(observer_factory=lambda: observer, supervise_in_background=False),
    )
    monitor.start()
    try:
        [handler] = observer.handlers
        staging = str(tmp_path / ".ralph-write.0123")
        handler.dispatch(FileCreatedEvent(staging))
        handler.dispatch(FileMovedEvent(staging, str(tmp_path / "app.py")))
        handler.dispatch(FileMovedEvent(str(tmp_path / "a.py"), str(tmp_path / "b.py")))
        handler.flush()
        assert awareness_for_workspace(tmp_path).drain() == ["app.py", "a.py", "b.py"]
    finally:
        monitor.stop()
        release_workspace_awareness(tmp_path)
