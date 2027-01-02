from __future__ import annotations

import errno
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.cli.commands.stopped_run import settle_a_stopped_run
from ralph.project_policy.restored_work import (
    forget_resolved_work,
    resolved_work_for_analysis,
    resolved_work_for_development,
)
from ralph.workspace.scope import WorkspaceScope
from tests.project_policy._landing_process import KILLED_IN_A_COPY

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_CHILD = Path(__file__).with_name("_landing_process.py")
_LAND = "printf 'landed\\n' > landed.txt; git add landed.txt; git commit -q -m landed -- landed.txt"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _files(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if name.startswith((".git/", ".agent", "landed.txt")) or name == ".git":
            continue
        if path.is_symlink():
            found[name] = f"link {path.readlink()}"
        elif path.is_file():
            found[name] = f"{path.stat().st_mode & 0o111:o} {path.read_bytes()!r}"
    return found


@dataclass(frozen=True)
class _Developed:
    root: Path
    files: dict[str, str]
    status: str


def _copy(source: Path, folder: Path) -> Path:
    return Path(shutil.copytree(source, folder / "repo", symlinks=True))


@pytest.fixture(scope="module")
def developed(_git_repo_template: Path, tmp_path_factory: pytest.TempPathFactory) -> _Developed:
    root = _copy(_git_repo_template, tmp_path_factory.mktemp("developed"))
    for name in ("app.txt", "gone.txt", "tool.sh", "part.txt", "picture.bin"):
        (root / name).write_text(f"{name}\n" * 5, encoding="utf-8")
    (root / ".gitignore").write_text(".agent/\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "--quiet", "-m", "base")
    (root / "app.txt").write_text("app.txt\n" * 5 + "developed\n", encoding="utf-8")
    (root / "gone.txt").unlink()
    (root / "tool.sh").chmod(0o755)
    (root / "picture.bin").write_bytes(b"\x00\xff\x01")
    (root / "part.txt").write_text("staged\n", encoding="utf-8")
    _git(root, "add", "part.txt")
    (root / "part.txt").write_text("staged\nnot staged\n", encoding="utf-8")
    (root / "new").mkdir()
    (root / "new" / "ü name.txt").write_text("new\n", encoding="utf-8")
    (root / "new" / "run.sh").write_text("run\n", encoding="utf-8")
    (root / "new" / "run.sh").chmod(0o755)
    (root / "new" / "link").symlink_to("nowhere")
    return _Developed(root, _files(root), _git(root, "status", "--porcelain", "-z"))


@pytest.fixture
def work(developed: _Developed, tmp_path: Path) -> Path:
    return _copy(developed.root, tmp_path)


@pytest.fixture
def shown() -> Iterator[list[str]]:
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), level="WARNING")
    yield messages
    logger.remove(sink)


def _shim(folder: Path, script: str) -> str:
    folder.mkdir(exist_ok=True)
    path = os.environ["PATH"]
    git = folder / "git"
    git.write_text(
        f'#!/bin/bash\nREAL={shutil.which("git")}\n{script}\nexec $REAL "$@"\n', encoding="utf-8"
    )
    git.chmod(0o755)
    return f"{folder}:{path}"


class _Child:
    def __init__(self, server: subprocess.Popen[str], said: Path, pid: int) -> None:
        self.pid = pid
        self.server = server
        self._said = said
        self._code: int | None = None

    def wait(self) -> int:
        if self._code is None:
            assert self.server.stdout is not None
            self._code = int(self.server.stdout.readline())
        return self._code

    def said(self) -> str:
        return self._said.read_text(encoding="utf-8", errors="replace")


class _Landings:
    def __init__(self, server: subprocess.Popen[str]) -> None:
        self.server = server

    def begin(self, root: Path, body: str | None, path: str) -> _Child:
        said = root.parent / "said"
        request = {"root": str(root), "body": body, "path": path, "said": str(said)}
        assert self.server.stdin is not None
        assert self.server.stdout is not None
        self.server.stdin.write(json.dumps(request) + "\n")
        self.server.stdin.flush()
        return _Child(self.server, said, int(self.server.stdout.readline()))

    def killed(self, root: Path, body: str | None = _LAND, script: str = "") -> None:
        child = self.begin(root, body, _shim(root.parent / "shim", script))
        assert child.wait() == -signal.SIGKILL, child.said()

    def killed_while_writing(self, root: Path) -> Path:
        script = 'case "$*" in *"restore --source"*) $REAL "$@"; kill -9 $PPID; exit 1;; esac'
        self.killed(root, None, script)
        (copies,) = (root / ".agent" / "tmp").glob("landing-*")
        return copies


@pytest.fixture(scope="module")
def landings() -> Iterator[_Landings]:
    with subprocess.Popen(
        (sys.executable, str(_CHILD)), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as server:
        yield _Landings(server)


@pytest.fixture(scope="module")
def _stopped_template(
    developed: _Developed, landings: _Landings, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    root = _copy(developed.root, tmp_path_factory.mktemp("stopped"))
    landings.killed(root, f"{_LAND}; kill -9 $PPID; sleep 0.1")
    return root


@pytest.fixture
def stopped(_stopped_template: Path, tmp_path: Path) -> Path:
    return _copy(_stopped_template, tmp_path)


def _killing(pattern: str, *, first: str = "") -> str:
    return f'case "$*" in *"{pattern}"*) {first} kill -9 $PPID; exit 1;; esac'


def _start(root: Path) -> str:
    return settle_a_stopped_run(WorkspaceScope(root), None, resume=True).blocker


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + 20
    while not path.exists():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def _state(root: Path) -> list[Path]:
    return [p for p in (root / ".git" / "ralph-landing").iterdir() if p.name != "recovery.lock"]


_kill_positions = pytest.mark.parametrize(
    ("body", "script"),
    [
        (f"{_LAND}; kill -9 $PPID; sleep 0.1", ""),
        ("kill -9 $PPID; sleep 0.1", ""),
        (_LAND, _killing("stash apply")),
        (_LAND, _killing("stash apply", first='$REAL "$@";')),
        (_LAND, _killing("stash drop")),
        (_LAND, _killing("stash drop", first='$REAL "$@";')),
        (_LAND, _killing("stash push", first='$REAL "$@";')),
        (_LAND, _killing("stash push")),
    ],
    ids=[
        "after-the-landing",
        "before-the-landing",
        "before-putting-back",
        "after-putting-back",
        "before-dropping",
        "after-dropping",
        "after-setting-aside",
        "before-setting-aside",
    ],
)


@_kill_positions
def test_the_next_start_brings_everything_back(
    work: Path, landings: _Landings, body: str, script: str
) -> None:
    before, status = _files(work), _git(work, "status", "--porcelain")
    landings.killed(work, body, script)

    assert _start(work) == ""

    assert _files(work) == before
    assert _git(work, "status", "--porcelain") == status
    assert _git(work, "stash", "list") == ""
    assert _state(work) == []
    assert resolved_work_for_analysis(work, "") == ""


def test_a_half_finished_push_is_completed(work: Path, landings: _Landings) -> None:
    before = _files(work)
    steps = '$REAL "$@"; $REAL checkout stash@{0} -- app.txt tool.sh; rm new/link;'
    landings.killed(work, script=_killing("stash push", first=steps))
    (work / "new").mkdir(exist_ok=True)
    (work / "new" / "run.sh").write_text("run\n", encoding="utf-8")
    (work / "new" / "run.sh").chmod(0o755)

    assert _start(work) == ""

    assert _files(work) == before
    assert _git(work, "stash", "list") == ""


def test_a_file_changed_after_the_kill_is_left_alone_and_named(
    stopped: Path, developed: _Developed
) -> None:
    before = developed.files
    (stopped / "tool.sh").write_text("mine\n", encoding="utf-8")

    assert _start(stopped) == ""

    after = _files(stopped)
    assert after.pop("tool.sh") == "0 b'mine\\n'"
    assert after == {name: text for name, text in before.items() if name != "tool.sh"}
    assert _git(stopped, "stash", "list") != ""
    assert "- `tool.sh`" in resolved_work_for_analysis(stopped, "")
    assert _state(stopped) == []


def test_what_landed_in_the_same_files_survives(work: Path, landings: _Landings) -> None:
    before = _files(work)
    land = (
        "printf 'head\\n' | cat - app.txt > x; mv x app.txt; echo other > tool.sh;"
        "echo other > picture.bin; mkdir -p new; echo other > new/run.sh;"
        "git add -A; git commit -q -m landed; kill -9 $PPID; sleep 0.1"
    )
    landings.killed(work, land)

    assert _start(work) == ""

    after = _files(work)
    assert after["app.txt"] == "0 " + repr(b"head\n" + b"app.txt\n" * 5 + b"developed\n")
    assert after["picture.bin"] == after["new/run.sh"] == "0 b'other\\n'"
    assert after["tool.sh"] == "111 b'other\\n'"
    assert after["new/link"] == before["new/link"]
    assert after["part.txt"] == before["part.txt"]
    note = resolved_work_for_analysis(work, "")
    sha = _git(work, "stash", "list", "--format=%H").strip()
    assert f"`{sha}:picture.bin`" in note
    assert f"`{sha}^3:new/run.sh`" in note


def test_a_restore_that_is_killed_twice_is_repeated_and_done_files_are_not_touched(
    stopped: Path,
    developed: _Developed,
) -> None:
    before = developed.files
    folder = stopped / ".git" / "ralph-landing"
    record = next(folder.glob("*.landing.json"))
    (stopped / "app.txt").write_text("app.txt\n" * 5, encoding="utf-8")
    journal = folder / record.name.replace(".landing.json", ".done")
    journal.write_text("app.txt\0", encoding="utf-8")

    assert _start(stopped) == ""

    after = _files(stopped)
    assert after.pop("app.txt") == "0 " + repr(b"app.txt\n" * 5)
    assert after == {name: text for name, text in before.items() if name != "app.txt"}
    assert _start(stopped) == ""
    assert _files(stopped)["app.txt"] == "0 " + repr(b"app.txt\n" * 5)


def test_a_reported_failure_is_never_repeated_at_a_later_start(
    work: Path, landings: _Landings
) -> None:
    land = (
        "echo other > new-file; mkdir -p new; echo other > new/run.sh; git add -A; git commit -qm x"
    )
    child = landings.begin(work, land, os.environ["PATH"])
    assert child.wait() == 0, child.said()
    assert _git(work, "stash", "list") != ""
    assert "^3:new/run.sh`" in resolved_work_for_analysis(work, "")
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "went on")
    (work / "gone.txt").write_text("back\n", encoding="utf-8")
    before = _files(work)

    assert _start(work) == ""

    assert _files(work) == before
    assert _git(work, "stash", "list") != ""


@pytest.mark.parametrize("step", ["push", "apply"])
def test_a_git_left_over_from_a_dead_run_is_ended_first(
    work: Path, landings: _Landings, step: str
) -> None:
    before = _files(work)
    waiting = work.parent / "waiting"
    pipe = work.parent / "pipe"
    os.mkfifo(pipe)
    script = (
        f'case "$*" in *"stash {step}"*) $REAL hash-object --stdin < {pipe} & '
        f"touch {waiting}; kill -9 $PPID; exit 1;; esac"
    )
    holder = os.open(pipe, os.O_RDWR)
    try:
        child = landings.begin(work, _LAND, _shim(work.parent / "shim", script))
        _wait_for(waiting)
        child.wait()
        assert _start(work) == ""
    finally:
        os.close(holder)

    assert _files(work) == before
    assert _git(work, "stash", "list") == ""


def test_a_program_that_is_neither_git_nor_ralph_is_ignored_and_left_running(
    work: Path, landings: _Landings
) -> None:
    before = _files(work)
    number = work.parent / "number"
    script = (
        f'case "$*" in *"stash apply"*) sleep 25 >/dev/null 2>&1 & echo $! > {number}; '
        "kill -9 $PPID; exit 1;; esac"
    )
    landings.killed(work, script=script)
    left_over = int(number.read_text(encoding="utf-8"))
    try:
        assert _start(work) == ""
        os.kill(left_over, 0)
    finally:
        os.kill(left_over, signal.SIGKILL)

    assert _files(work) == before


def test_a_second_start_beside_a_living_run_changes_nothing(
    work: Path, landings: _Landings
) -> None:
    ready = work.parent / "ready"
    pipe = work.parent / "pipe"
    os.mkfifo(pipe)
    holder = os.open(pipe, os.O_RDWR)
    child = landings.begin(work, f"touch {ready}; cat {pipe}", os.environ["PATH"])
    try:
        _wait_for(ready)
        during = _files(work)
        blocker = _start(work)
        assert str(child.pid) in blocker
        assert _files(work) == during
        assert _git(work, "stash", "list") != ""
        assert len(_state(work)) == 2
        os.kill(child.pid, 0)
    finally:
        os.kill(child.pid, signal.SIGKILL)
        os.close(holder)
        child.wait()


def test_a_stash_of_another_worktree_dropped_by_a_killed_run_comes_back(
    work: Path, landings: _Landings
) -> None:
    other = work.parent / "other"
    _git(work, "worktree", "add", "--quiet", "--detach", str(other))
    (other / "app.txt").write_text("theirs\n", encoding="utf-8")
    first = f'$REAL -C {other} stash push -q -m theirs; $REAL "$@";'
    before = _files(work)
    landings.killed(work, script=_killing("stash drop", first=first))
    assert "theirs" not in _git(work, "stash", "list")

    assert _start(work) == ""

    assert _files(work) == before
    listed = _git(work, "stash", "list").splitlines()
    assert len(listed) == 1
    assert "theirs" in listed[0]
    assert _git(work, "show", "stash@{0}:app.txt") == "theirs\n"
    assert _state(work) == []


def test_two_starts_do_not_put_the_same_work_back_at_the_same_time(
    stopped: Path, landings: _Landings, developed: _Developed
) -> None:
    before = developed.files
    waiting, pipe = stopped.parent / "waiting", stopped.parent / "pipe"
    os.mkfifo(pipe)
    holder = os.open(pipe, os.O_RDWR)
    script = f'case "$*" in *"merge-tree"*) touch {waiting}; read -r _ < {pipe};; esac'
    first = landings.begin(stopped, None, _shim(stopped.parent / "slow", script))
    try:
        _wait_for(waiting)
        blocker = _start(stopped)
        assert str(first.pid) in blocker
        assert _files(stopped) != before
    finally:
        os.write(holder, b"go\n" * 4)
        first.wait()
        os.close(holder)

    assert first.wait() == 0, first.said()
    assert _files(stopped) == before


def _with_an_open_file(landings: _Landings, work: Path) -> str:
    land = (
        "echo other > tool.sh; git add tool.sh; git commit -q -m landed; kill -9 $PPID; sleep 0.1"
    )
    landings.killed(work, land)
    return _git(work, "stash", "list", "--format=%H").strip()


def test_the_start_names_the_open_file_and_the_saved_version(
    work: Path, landings: _Landings, monkeypatch: pytest.MonkeyPatch
) -> None:
    (work / "tool.sh").write_text("developed\n", encoding="utf-8")
    sha = _with_an_open_file(landings, work)

    settled = settle_a_stopped_run(WorkspaceScope(work), None, resume=True)

    assert settled.blocker == ""
    assert len(settled.notices) == 1
    said = settled.notices[0]
    assert "tool.sh" in said
    assert "app.txt" not in said
    assert "Nothing is lost" in said
    assert f"commit {sha}" in said
    _broken_git(work, monkeypatch, "ls-tree")
    assert f"`{sha}:tool.sh`" in resolved_work_for_analysis(work, "")


def test_a_second_kill_keeps_the_note_and_newer_work(work: Path, landings: _Landings) -> None:
    (work / "tool.sh").write_text("developed\n", encoding="utf-8")
    sha = _with_an_open_file(landings, work)
    script = (
        'case "$*" in *"update-ref refs/worktree/ralph-restored-work"*) '
        '$REAL "$@"; kill -9 $PPID; exit 1;; esac'
    )
    landings.killed(work, None, script)
    base = "app.txt\n" * 5
    (work / "app.txt").write_text(base, encoding="utf-8")
    (work / "new" / "run.sh").unlink()
    (work / "part.txt").write_text("newer\n", encoding="utf-8")
    _git(work, "commit", "--quiet", "-m", "newer", "--", "part.txt")
    newer = _files(work)

    for _start_number in range(2):
        assert _start(work) == ""
        assert _files(work) == newer
        note = resolved_work_for_analysis(work, "")
        assert f"`{sha}:tool.sh`" in note
        assert _git(work, "stash", "list", "--format=%H").strip() == sha
    assert _state(work) == []


def test_an_analysis_cannot_close_a_file_that_no_development_agent_was_told_about(
    work: Path,
    landings: _Landings,
) -> None:
    (work / "tool.sh").write_text("developed\n", encoding="utf-8")
    _with_an_open_file(landings, work)
    assert _start(work) == ""
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "in between")

    forget_resolved_work(work)
    assert "- `tool.sh`" in resolved_work_for_analysis(work, "")

    assert "- `tool.sh`" in resolved_work_for_development(work, "")
    assert "- `tool.sh`" in resolved_work_for_analysis(work, "")
    forget_resolved_work(work)
    assert resolved_work_for_analysis(work, "") == ""


def _is_back(work: Path, before: dict[str, str], status: str) -> None:
    assert _files(work) == before
    assert _git(work, "status", "--porcelain", "-z") == status
    assert _git(work, "stash", "list") == ""
    assert _state(work) == []


@pytest.mark.parametrize("already_back", [False, True])
def test_names_with_line_breaks_and_quotes_come_back(
    work: Path, landings: _Landings, *, already_back: bool
) -> None:
    for name in ("two\nlines.txt", '"quoted".txt'):
        (work / name).write_text("new\n", encoding="utf-8")
    before, status = _files(work), _git(work, "status", "--porcelain", "-z")
    landings.killed(
        work, script=_killing("stash apply", first='$REAL "$@";' if already_back else "")
    )

    assert _start(work) == ""

    _is_back(work, before, status)


@pytest.mark.parametrize("step", ["merge-tree", "hash-object", "restore --source"])
def test_a_failed_git_call_stops_the_start_and_the_next_one_finishes(
    stopped: Path, developed: _Developed, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    before, status = developed.files, developed.status
    sha = _git(stopped, "stash", "list", "--format=%H").strip()
    (stopped / "tool.sh").chmod(0o755)
    failing = _shim(
        stopped.parent / "failing",
        f'case "$*" in *"{step}"*) echo "disk full" >&2; exit 128;; esac',
    )

    with monkeypatch.context() as patched:
        patched.setenv("PATH", failing)
        blocker = _start(stopped)

    assert "disk full" in blocker
    assert f"commit {sha}" in blocker
    assert _state(stopped) != []
    assert _start(stopped) == ""
    _is_back(stopped, before, status)


def _file_to_folder(work: Path) -> None:
    (work / "app.txt").unlink()
    (work / "app.txt" / "deep").mkdir(parents=True)
    (work / "app.txt" / "deep" / "in.txt").write_text("in\n", encoding="utf-8")


def _folder_to_file(work: Path) -> None:
    for name in ("one", "deep/two"):
        (work / "folder" / name).parent.mkdir(parents=True, exist_ok=True)
        (work / "folder" / name).write_text("old\n", encoding="utf-8")
    _git(work, "add", "folder")
    _git(work, "commit", "--quiet", "-m", "folder", "--", "folder")
    for name in ("one", "deep/two"):
        (work / "folder" / name).unlink()
    (work / "folder" / "deep").rmdir()
    (work / "folder").rmdir()
    (work / "folder").write_text("a file now\n", encoding="utf-8")


@pytest.mark.parametrize("change", [_file_to_folder, _folder_to_file])
def test_a_file_that_became_a_folder_and_the_other_way_round_come_back(
    work: Path, landings: _Landings, change: Callable[[Path], None]
) -> None:
    change(work)
    before, status = _files(work), _git(work, "status", "--porcelain", "-z")
    landings.killed(work, f"{_LAND}; kill -9 $PPID; sleep 0.1")

    assert _start(work) == ""

    _is_back(work, before, status)


@pytest.mark.parametrize(
    ("change", "changed_since", "kept"),
    [
        (_file_to_folder, "app.txt", ()),
        (_folder_to_file, "folder/one", ("folder/deep/two",)),
    ],
)
def test_neither_half_of_such_a_change_is_put_back_alone(
    work: Path,
    landings: _Landings,
    change: Callable[[Path], None],
    changed_since: str,
    kept: tuple[str, ...],
) -> None:
    change(work)
    landings.killed(work, f"{_LAND}; kill -9 $PPID; sleep 0.1")
    (work / changed_since).write_text("somebody else\n", encoding="utf-8")

    assert _start(work) == ""

    after = _files(work)
    assert after[changed_since] == "0 b'somebody else\\n'"
    assert all(name in after for name in kept)
    assert _git(work, "stash", "list") != ""


@pytest.mark.parametrize("landed", [False, True])
def test_a_file_that_was_removed_from_git_and_written_again(
    work: Path, landings: _Landings, *, landed: bool
) -> None:
    _git(work, "rm", "--quiet", "--cached", "--force", "tool.sh")
    before, status = _files(work), _git(work, "status", "--porcelain", "-z")
    land = "echo other > tool.sh; git add tool.sh; git commit -q -m landed" if landed else _LAND
    landings.killed(work, f"{land}; kill -9 $PPID; sleep 0.1")

    assert _start(work) == ""

    if not landed:
        _is_back(work, before, status)
        return
    assert (work / "tool.sh").read_text(encoding="utf-8") == "other\n"
    sha = _git(work, "stash", "list", "--format=%H").strip()
    assert _git(work, "show", f"{sha}:tool.sh") == "tool.sh\n" * 5
    assert f"`{sha}:tool.sh`" in resolved_work_for_analysis(work, "")


def test_only_missing_staging_keeps_the_stash_and_does_not_stop_the_start(
    stopped: Path, developed: _Developed, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = developed.files
    failing = _shim(stopped.parent / "failing", 'case "$*" in *--index-info*) exit 128;; esac')
    monkeypatch.setenv("PATH", failing)

    assert _start(stopped) == ""

    assert _files(stopped) == before
    assert _git(stopped, "stash", "list") != ""
    assert "- `part.txt`" in resolved_work_for_analysis(stopped, "")


def test_work_comes_back_when_the_state_folder_is_on_another_disk(
    stopped: Path, developed: _Developed, monkeypatch: pytest.MonkeyPatch
) -> None:
    before, status = developed.files, developed.status
    state, replace = stopped / ".agent", Path.replace

    def across(source: Path, target: Path) -> Path:
        if source.is_relative_to(state) and not target.is_relative_to(state):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", across)

    assert _start(stopped) == ""

    _is_back(stopped, before, status)


def _give_up(work: Path, blocker: str) -> None:
    command = re.search(r"run `(rm [^`]+)`", blocker)
    assert command is not None
    subprocess.run(("sh", "-c", command.group(1)), cwd=work.parent, check=True)


def _remove_the_stash(work: Path, _blocker: str) -> None:
    _git(work, "stash", "drop")


def _put_back_by_hand(work: Path, _blocker: str) -> None:
    _git(work, "stash", "apply", "--index")


def _put_back_without_the_index(work: Path, _blocker: str) -> None:
    _git(work, "stash", "apply")


@pytest.mark.parametrize(
    ("way_out", "saved_entries"),
    [
        (_give_up, 1),
        (_remove_the_stash, 0),
        (_put_back_by_hand, 0),
        (_put_back_without_the_index, 1),
    ],
)
def test_a_settled_record_never_blocks_a_start_even_if_git_keeps_failing(
    stopped: Path,
    monkeypatch: pytest.MonkeyPatch,
    way_out: Callable[[Path, str], None],
    saved_entries: int,
) -> None:
    failing = _shim(stopped.parent / "failing", 'case "$*" in *merge-tree*) exit 129;; esac')
    monkeypatch.setenv("PATH", failing)
    blocker = _start(stopped)
    assert blocker != ""
    way_out(stopped, blocker)
    settled = _files(stopped)

    for _start_number in range(2):
        assert _start(stopped) == ""
        assert _files(stopped) == settled
    assert len(_git(stopped, "stash", "list").splitlines()) == saved_entries


def test_the_message_of_a_failed_start_is_complete(
    stopped: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = _git(stopped, "stash", "list", "--format=%H").strip()
    record = next((stopped / ".git" / "ralph-landing").glob("*.landing.json"))
    words = "fatal: unable to write tree: No space left on device"
    failing = _shim(
        stopped.parent / "failing",
        f'case "$*" in *merge-tree*) echo "{words}" >&2; exit 128;; esac',
    )
    monkeypatch.setenv("PATH", failing)

    blocker = _start(stopped)

    assert blocker.startswith("the disk is full")
    assert words in blocker
    assert f"commit {sha}" in blocker
    assert "the next start tries again" in blocker
    assert f"`rm {record}`" in blocker
    assert f"git -C {stopped} worktree add" in blocker


def _broken_git(work: Path, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    failing = _shim(work.parent / "failing", f'case "$*" in *"{step}"*) exit 128;; esac')
    monkeypatch.setenv("PATH", failing)


_STEPS = ["stash list", "diff --", "hash-object", "rev-list", "ls-tree"]


@pytest.mark.parametrize("step", _STEPS)
def test_work_that_is_back_never_blocks_a_start_whatever_git_command_fails(
    work: Path, landings: _Landings, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    before = _files(work)
    landings.killed(work, script=_killing("stash drop"))
    _broken_git(work, monkeypatch, step)

    for _start_number in range(2):
        assert _start(work) == ""
        assert _files(work) == before


def test_a_stash_that_is_gone_never_blocks_a_start_when_git_cannot_list_stashes(
    stopped: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(stopped, "stash", "drop")
    settled = _files(stopped)
    _broken_git(stopped, monkeypatch, "stash list")

    assert _start(stopped) == ""

    assert _files(stopped) == settled
    assert _state(stopped) == []


def test_work_still_in_the_stash_comes_back_when_git_cannot_list_stashes(
    stopped: Path, developed: _Developed, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = developed.files
    _broken_git(stopped, monkeypatch, "stash list")

    assert _start(stopped) == ""

    assert _files(stopped) == before


@pytest.mark.parametrize("step", ["diff --", "hash-object", "rev-list", "ls-tree"])
def test_work_that_is_not_back_is_never_taken_for_settled(
    stopped: Path, developed: _Developed, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    before = developed.files
    (stopped / "tool.sh").chmod(0o755)
    with monkeypatch.context() as patched:
        _broken_git(stopped, patched, step)
        assert _start(stopped) != ""
    assert _git(stopped, "stash", "list") != ""

    assert _start(stopped) == ""
    assert _files(stopped) == before


def test_an_unreadable_stash_list_is_no_proof_that_the_stash_is_gone(
    stopped: Path, developed: _Developed, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = developed.files
    log = stopped / ".git" / "logs" / "refs" / "stash"
    aside = log.rename(stopped.parent / "stash-log")
    with monkeypatch.context() as patched:
        _broken_git(stopped, patched, "stash list")
        blocker = _start(stopped)
    assert "It is not certain" in blocker
    assert "Nothing is lost" not in blocker
    aside.rename(log)

    assert _start(stopped) == ""
    assert _files(stopped) == before


@pytest.mark.parametrize("record_removed", [False, True])
def test_copies_of_a_killed_start_are_removed_while_the_stash_is_there(
    stopped: Path, landings: _Landings, developed: _Developed, *, record_removed: bool
) -> None:
    before = developed.files
    copies = landings.killed_while_writing(stopped)
    if record_removed:
        next((stopped / ".git" / "ralph-landing").glob("*.landing.json")).unlink()

    settled = settle_a_stopped_run(WorkspaceScope(stopped), None, resume=True)

    assert (settled.blocker, settled.notices) == ("", ())
    assert not copies.exists()
    assert _state(stopped) == []
    assert record_removed or _files(stopped) == before


@pytest.mark.parametrize("record_removed", [False, True])
def test_copies_that_may_be_the_last_ones_stay_and_are_mentioned_once(
    stopped: Path, landings: _Landings, *, record_removed: bool
) -> None:
    copies = landings.killed_while_writing(stopped)
    held = _files(copies)
    _git(stopped, "stash", "drop")
    if record_removed:
        next((stopped / ".git" / "ralph-landing").glob("*.landing.json")).unlink()

    first = settle_a_stopped_run(WorkspaceScope(stopped), None, resume=True)
    second = settle_a_stopped_run(WorkspaceScope(stopped), None, resume=True)

    (kept,) = (stopped / ".agent" / "tmp").glob("kept-landing-*")
    assert _files(kept) == held
    assert first.blocker == second.blocker == ""
    assert len(first.notices) == 1
    assert str(kept) in first.notices[0]
    assert second.notices == ()


def test_a_folder_with_something_unknown_in_it_is_not_replaced(
    work: Path, landings: _Landings
) -> None:
    _folder_to_file(work)
    landings.killed(work, f"{_LAND}; kill -9 $PPID; sleep 0.1")
    (work / "folder" / "deep" / "mine.txt").write_text("mine\n", encoding="utf-8")

    assert _start(work) == ""

    after = _files(work)
    assert after["folder/deep/mine.txt"] == "0 b'mine\\n'"
    assert {"folder/one", "folder/deep/two"} <= after.keys()
    assert "- `folder`" in resolved_work_for_analysis(work, "")


@_kill_positions
def test_work_comes_back_when_the_state_folder_is_a_link_and_the_recovery_is_killed_too(
    work: Path, landings: _Landings, tmp_path: Path, body: str, script: str
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "mine.txt").write_text("mine\n", encoding="utf-8")
    (work / ".agent").symlink_to(elsewhere)
    with (work / ".git" / "info" / "exclude").open("a", encoding="utf-8") as exclude:
        exclude.write("/.agent\n")
    before, status = _files(work), _git(work, "status", "--porcelain", "-z")
    landings.killed(work, body, script)
    if _files(work) != before:
        landings.killed_while_writing(work)

    assert _start(work) == ""

    _is_back(work, before, status)
    assert _state(work) == []
    assert [path.name for path in elsewhere.rglob("*") if path.is_file()] == ["mine.txt"]
    assert (work / ".agent").is_symlink()


@pytest.mark.parametrize("stash_dropped", [False, True])
def test_half_a_copy_beside_the_target_is_removed_at_the_next_start(
    stopped: Path, landings: _Landings, developed: _Developed, *, stash_dropped: bool
) -> None:
    before = developed.files
    landings.killed(stopped, KILLED_IN_A_COPY)
    (half,) = [path for path in stopped.rglob(".ralph-write*") if ".agent" not in path.parts]
    foreign = half.with_name(".ralph-write.somebody-else")
    foreign.write_text("mine\n", encoding="utf-8")
    if stash_dropped:
        _git(stopped, "stash", "drop")

    assert _start(stopped) == ""

    assert not half.exists()
    assert foreign.read_text(encoding="utf-8") == "mine\n"
    foreign.unlink()
    assert stash_dropped or _files(stopped) == before
    assert _state(stopped) == []


def test_a_clean_up_that_keeps_failing_never_stops_a_start(
    stopped: Path,
    landings: _Landings,
    developed: _Developed,
    monkeypatch: pytest.MonkeyPatch,
    shown: list[str],
) -> None:
    before = developed.files
    copies = landings.killed_while_writing(stopped)

    def undeletable(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    with monkeypatch.context() as patched:
        patched.setattr(shutil, "rmtree", undeletable)
        for _start_number in range(2):
            shown.clear()
            settled = settle_a_stopped_run(WorkspaceScope(stopped), None, resume=True)
            assert (settled.blocker, settled.notices) == ("", ())
            assert _files(stopped) == before
            assert copies.exists()
            assert [str(copies.parent) in line for line in shown] == [True]
        assert _git(stopped, "stash", "list") == ""

    assert _start(stopped) == ""
    assert list(copies.parent.glob("*landing-*")) == []
    assert _state(stopped) == []


def test_a_record_that_cannot_be_deleted_never_stops_a_start(
    stopped: Path, developed: _Developed, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = developed.files
    unlink = Path.unlink

    def undeletable(path: Path, *, missing_ok: bool = False) -> None:
        if path.parent.name == "ralph-landing":
            raise PermissionError(errno.EACCES, "Permission denied")
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "unlink", undeletable)
        assert _start(stopped) == ""
        assert _files(stopped) == before
        (stopped / "app.txt").write_text("newer\n", encoding="utf-8")
        assert _start(stopped) == ""
        assert _files(stopped)["app.txt"] == "0 b'newer\\n'"

    assert _start(stopped) == ""
    assert _files(stopped)["app.txt"] == "0 b'newer\\n'"


def test_only_ralphs_own_empty_folder_is_removed(work: Path) -> None:
    state = work / ".git" / "ralph-landing"
    own = state / f"dropped-{'a' * 40}-{'b' * 32}"
    foreign = state / "dropped-by-somebody"
    own.mkdir(parents=True)
    foreign.mkdir()

    assert _start(work) == ""

    assert not own.exists()
    assert foreign.exists()
