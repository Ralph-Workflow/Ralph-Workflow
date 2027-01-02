from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git import git_command_queue, saved_local_files
from ralph.git.git_run_result import GitRunResult
from ralph.git.operations import stage_all
from ralph.git.saved_local_files import name_saved_files, save_files
from ralph.pipeline.auto_integrate import auto_integrate_after_commit
from ralph.pipeline.auto_integrate_rebase_merge import run_rebase_or_merge
from ralph.pipeline.rebase_state import RebaseState
from ralph.project_policy.integration_recovery import recover_interrupted_integration
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from ralph.git.git_call_policy import GitCallClass
    from ralph.git.subprocess_runner import GitRunOptions

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_what_a_kill_left_behind_is_put_right_at_a_later_start": (
        "a start takes leftovers out of the project at once, not after an hour, because a commit "
        "could pick them up until then; an edited one is kept in the git folder and named there"
    ),
    "test_a_landing_goes_on_and_the_users_version_is_saved_and_named": (
        "the shown command copies into a new folder in the home folder now, where no commit of the "
        "run can pick the file up; the test gives it a home folder and checks the same content"
    ),
    "test_a_file_and_a_folder_at_the_same_place": (
        "the shown command copies into a new folder in the home folder now, where no commit of the "
        "run can pick the file up; the test gives it a home folder and checks the same content"
    ),
    "test_the_shown_command_never_writes_through_a_link_from_main": (
        "the shown command copies into a new folder in the home folder now, where no commit of the "
        "run can pick the file up; the test gives it a home folder and checks the same content"
    ),
    "test_the_shown_command_writes_nothing_when_its_target_is_taken_meanwhile": (
        "the shown command copies into a new folder in the home folder now, where no commit of the "
        "run can pick the file up; the test gives it a home folder and checks the same content"
    ),
    "test_the_shown_command_works_for_a_name_with_spaces_and_quotes": (
        "the shown command copies into a new folder in the home folder now, where no commit of the "
        "run can pick the file up; the test gives it a home folder and checks the same content"
    ),
    "test_a_file_that_cannot_be_put_back_is_named": (
        "the shown command copies into a new folder in the home folder now, where no commit of the "
        "run can pick the file up; the test gives it a home folder and checks the same content"
    ),
}

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]

_MINE = "only here\n"
_LANDED = "from main\n"


class _Run:
    def __init__(self, base: Path) -> None:
        self.main = base / "main"
        self.root = base / "run"
        self.main.mkdir()
        self.git("init", "-qb", "main", at=self.main)
        self.git("config", "user.name", "Ralph Test", at=self.main)
        self.git("config", "user.email", "test@ralph.internal", at=self.main)
        self.commit(self.main, "base.txt", "base\n")
        self.git("worktree", "add", "-qb", "feature", str(self.root), at=self.main)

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

    def commit(self, tree: Path, name: str, text: str = _LANDED) -> None:
        self.write(tree, name, text)
        self.git("add", "-f", name, at=tree)
        self.git("commit", "-qm", f"add {name}", at=tree)

    def write(self, tree: Path, name: str, text: str = _MINE) -> None:
        place = tree / name
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_text(text, encoding="utf-8")

    def land(self) -> RebaseState:
        config = UnifiedConfig.model_validate({"general": {"auto_integrate_target": "main"}})
        return auto_integrate_after_commit(config, WorkspaceScope(self.root), RebaseState())

    def landed(self) -> bool:
        return self.git("rev-parse", "main") == self.git("rev-parse", "feature")

    def saved(self) -> dict[str, Path]:
        store = self.main / ".git" / "ralph-saved-files"
        return {
            str(copy.relative_to(folder)): copy
            for folder in sorted(store.glob("*"))
            for copy in folder.rglob("*")
            if copy.is_symlink() or copy.is_file()
        }


@pytest.fixture
def run(tmp_path: Path) -> _Run:
    return _Run(tmp_path)


@pytest.fixture
def messages() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(
        lambda message: seen.append(str(message)), level="WARNING", format="{message}"
    )
    yield seen
    logger.remove(sink)


@pytest.fixture(name="home")
def _home(tmp_path: Path) -> Path:
    folder = tmp_path / "my home"
    folder.mkdir()
    return folder


def _after_saving(monkeypatch: pytest.MonkeyPatch, then: Callable[[], None]) -> None:
    save = saved_local_files.copy_whole_file

    def save_and_then(*args: object) -> None:
        save(*args)
        then()

    monkeypatch.setattr(saved_local_files, "copy_whole_file", save_and_then)


def _command_in(message: str) -> str:
    return message.split("in a new folder with `")[1].split("`", maxsplit=1)[0]


def _new_folder(command: str, home: Path) -> Path:
    return home / shlex.split(command)[3].removeprefix("~/")


def _run_it(command: str, home: Path) -> int:
    return subprocess.run(
        ["sh", "-c", command],
        check=False,
        capture_output=True,
        timeout=20,
        env={**os.environ, "HOME": str(home)},
    ).returncode


def _taken_back(message: str, home: Path) -> str:
    command = _command_in(message)
    assert _run_it(command, home) == 0
    (taken_back,) = _new_folder(command, home).iterdir()
    return taken_back.read_text(encoding="utf-8")


def test_a_landing_goes_on_and_the_users_version_is_saved_and_named(
    run: _Run, home: Path, messages: list[str]
) -> None:
    run.commit(run.main, "notes.txt")
    run.commit(run.root, "own.txt")
    run.write(run.root, "notes.txt")

    run.land()

    assert run.landed()
    assert run.git("rev-list", "--merges", "--count", "HEAD") == "0"
    assert (run.root / "notes.txt").read_text(encoding="utf-8") == _LANDED
    copy = run.saved()["notes.txt"]
    (named,) = [message for message in messages if "notes.txt" in message]
    assert str(copy) in named
    before = run.git("status", "--porcelain", "--ignored")
    assert _taken_back(named, home) == _MINE
    assert run.git("status", "--porcelain", "--ignored") == before
    assert (datetime.now(UTC) + timedelta(days=90)).date().isoformat() in named
    assert copy.read_text(encoding="utf-8") == _MINE


@pytest.mark.parametrize("kind", ["file", "link"])
def test_the_same_content_needs_neither_copy_nor_message(
    run: _Run, messages: list[str], kind: str
) -> None:
    if kind == "link":
        (run.main / "same").symlink_to("base.txt")
        run.git("add", "same", at=run.main)
        run.git("commit", "-qm", "link", at=run.main)
        (run.root / "same").symlink_to("base.txt")
    else:
        run.commit(run.main, "same")
        run.write(run.root, "same", _LANDED)
    run.commit(run.root, "own.txt")

    run.land()

    assert run.landed()
    assert run.saved() == {}
    assert not [message for message in messages if "are replaced" in message]


@pytest.mark.parametrize("ignored", [False, True])
@pytest.mark.parametrize(
    ("landed", "mine"), [("place", "place/deep/file"), ("place/deep/file", "place")]
)
def test_a_file_and_a_folder_at_the_same_place(
    run: _Run, home: Path, messages: list[str], landed: str, mine: str, ignored: bool
) -> None:
    run.commit(run.main, landed)
    run.commit(run.root, "own.txt")
    if ignored:
        (run.main / ".git" / "info" / "exclude").write_text("place\n", encoding="utf-8")
    run.write(run.root, mine)

    run.land()

    assert run.landed()
    assert (run.root / landed).read_text(encoding="utf-8") == _LANDED
    (named,) = [message for message in messages if "are replaced" in message]
    assert _taken_back(named, home) == _MINE


@pytest.mark.parametrize(
    ("place", "link", "leads_to"),
    [("notes", "other.txt", "other.txt"), ("notes/a.txt", "docs", "docs/a.txt")],
)
def test_the_shown_command_never_writes_through_a_link_from_main(
    run: _Run, home: Path, messages: list[str], place: str, link: str, leads_to: str
) -> None:
    run.commit(run.main, leads_to, "not yours\n")
    (run.main / "notes").symlink_to(link)
    run.git("add", "notes", at=run.main)
    run.git("commit", "-qm", "link", at=run.main)
    run.commit(run.root, "own.txt")
    run.write(run.root, place)

    run.land()

    assert run.landed()
    (named,) = [message for message in messages if "are replaced" in message]
    assert _taken_back(named, home) == _MINE
    assert (run.root / leads_to).read_text(encoding="utf-8") == "not yours\n"


@pytest.mark.parametrize("appears", ["link to a file", "link to a folder", "link loop", "file"])
def test_the_shown_command_writes_nothing_when_its_target_is_taken_meanwhile(
    run: _Run, home: Path, messages: list[str], tmp_path: Path, appears: str
) -> None:
    run.commit(run.main, "notes.txt")
    run.commit(run.root, "own.txt")
    run.write(run.root, "notes.txt")
    run.land()
    (named,) = [message for message in messages if "are replaced" in message]
    command = _command_in(named)
    target = _new_folder(command, home)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "file").write_text("not yours\n", encoding="utf-8")
    if appears == "file":
        target.write_text("not yours\n", encoding="utf-8")
    else:
        leads_to = {"link to a file": elsewhere / "file", "link to a folder": elsewhere}
        target.symlink_to(leads_to.get(appears, target))

    assert _run_it(command, home) != 0
    assert [entry.name for entry in elsewhere.iterdir()] == ["file"]
    assert (elsewhere / "file").read_text(encoding="utf-8") == "not yours\n"
    assert target.is_symlink() or target.read_text(encoding="utf-8") == "not yours\n"


def test_the_shown_command_works_for_a_name_with_spaces_and_quotes(
    run: _Run, home: Path, messages: list[str]
) -> None:
    name = "my 'own' \"notes\" $HOME.txt"
    run.commit(run.main, name)
    run.commit(run.root, "own.txt")
    run.write(run.root, name)

    run.land()

    (named,) = [message for message in messages if "are replaced" in message]
    assert _taken_back(named, home) == _MINE


def test_a_link_is_saved_as_a_link(run: _Run, tmp_path: Path) -> None:
    private = tmp_path / "private"
    private.write_text(_MINE, encoding="utf-8")
    run.commit(run.main, "link")
    run.commit(run.root, "own.txt")
    (run.root / "link").symlink_to(private)

    run.land()

    assert run.landed()
    assert run.saved()["link"].readlink() == private
    assert private.read_text(encoding="utf-8") == _MINE


def test_a_file_that_changes_while_it_is_saved_stays_and_is_named(
    run: _Run, messages: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run.commit(run.main, "notes.txt")
    run.commit(run.root, "own.txt")
    run.write(run.root, "notes.txt")
    _after_saving(monkeypatch, lambda: run.write(run.root, "notes.txt", "newer\n"))

    run.land()

    assert not run.landed()
    assert (run.root / "notes.txt").read_text(encoding="utf-8") == "newer\n"
    assert any("notes.txt stays where it is" in message for message in messages)
    assert not [message for message in messages if "are replaced" in message]
    assert sorted(path.name for path in run.root.iterdir()) == [
        ".agent",
        ".git",
        "base.txt",
        "notes.txt",
        "own.txt",
    ]


def test_a_file_that_cannot_be_saved_stays(
    run: _Run, messages: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run.commit(run.main, "notes.txt")
    run.commit(run.root, "own.txt")
    run.write(run.root, "notes.txt")

    def fail(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(saved_local_files, "copy_whole_file", fail)

    run.land()

    assert not run.landed()
    assert (run.root / "notes.txt").read_text(encoding="utf-8") == _MINE
    assert any("notes.txt: No space left on device" in message for message in messages)


def test_a_repository_of_its_own_is_not_moved(run: _Run, messages: list[str]) -> None:
    run.commit(run.main, "tool")
    run.commit(run.root, "own.txt")
    run.git("init", "-q", str(run.root / "tool"))
    run.write(run.root, "tool/work.txt")

    run.land()

    assert not run.landed()
    assert (run.root / "tool" / "work.txt").read_text(encoding="utf-8") == _MINE
    assert any("Move or remove the folder" in message for message in messages)


@pytest.mark.parametrize("ignored", [False, True])
def test_the_file_comes_back_when_the_landing_fails(
    run: _Run, messages: list[str], ignored: bool
) -> None:
    run.commit(run.main, "notes/a.txt")
    run.commit(run.main, "both.txt", "main\n")
    run.commit(run.root, "both.txt", "run\n")
    if ignored:
        (run.main / ".git" / "info" / "exclude").write_text("notes\n", encoding="utf-8")
    run.write(run.root, "notes/a.txt")
    place = run.root / "notes" / "a.txt"
    place.chmod(0o750)
    os.utime(place, (1_600_000_000, 1_600_000_000))

    run_rebase_or_merge(run.root, "main", None)

    assert not run.landed()
    assert place.read_text(encoding="utf-8") == _MINE
    assert (place.stat().st_mode & 0o777, place.stat().st_mtime) == (0o750, 1_600_000_000)
    assert run.saved() == {}
    assert not [message for message in messages if "are replaced" in message]


def test_a_newer_file_at_the_place_is_not_overwritten(
    run: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    run.commit(run.main, "notes.txt")
    run.commit(run.main, "both.txt", "main\n")
    run.commit(run.root, "both.txt", "run\n")
    run.write(run.root, "notes.txt")
    monkeypatch.setattr(
        "ralph.pipeline.auto_integrate_rebase_merge.endpoint_merge_with_resolution",
        lambda *_args: run.write(run.root, "notes.txt", "newer\n"),
    )

    run_rebase_or_merge(run.root, "main", None)

    assert (run.root / "notes.txt").read_text(encoding="utf-8") == "newer\n"
    assert run.saved()["notes.txt"].read_text(encoding="utf-8") == _MINE


def test_a_file_that_cannot_be_put_back_is_named(
    run: _Run, home: Path, messages: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run.commit(run.main, "notes.txt")
    run.commit(run.main, "both.txt", "main\n")
    run.commit(run.root, "both.txt", "run\n")
    run.write(run.root, "notes.txt")

    def fill_the_disk() -> None:
        def fail(*_args: object) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(saved_local_files, "copy_whole_file", fail)

    _after_saving(monkeypatch, fill_the_disk)

    run_rebase_or_merge(run.root, "main", None)

    copy = run.saved()["notes.txt"]
    assert copy.read_text(encoding="utf-8") == _MINE
    (named,) = [message for message in messages if "could not be put back" in message]
    assert _taken_back(named, home) == _MINE


def test_a_git_call_that_fails_never_costs_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = git_command_queue.route_run_git
    asked: list[Sequence[str]] = []
    failing = -1

    def one_fails(
        args: Sequence[str],
        *,
        cwd: Path | None,
        label: str,
        options: GitRunOptions | None = None,
        call_class: GitCallClass | None = None,
    ) -> GitRunResult:
        asked.append(args)
        if len(asked) - 1 == failing:
            return GitRunResult(args=tuple(args), returncode=128, stdout="", stderr="broken")
        return ask(args, cwd=cwd, label=label, options=options, call_class=call_class)

    monkeypatch.setattr(git_command_queue, "route_run_git", one_fails)

    def files_after_a_landing(name: str) -> tuple[str, str]:
        (tmp_path / name).mkdir()
        run = _Run(tmp_path / name)
        run.commit(run.main, "notes.txt")
        run.commit(run.root, "own.txt")
        run.write(run.root, "notes.txt")
        asked.clear()
        run_rebase_or_merge(run.root, "main", None)
        place = run.root / "notes.txt"
        copy = run.saved().get("notes.txt")
        return (
            place.read_text(encoding="utf-8") if place.exists() else "",
            copy.read_text(encoding="utf-8") if copy else "",
        )

    assert files_after_a_landing("none-fails") == (_LANDED, _MINE)
    calls = len(asked)
    assert calls > 5
    for failing in range(calls):
        assert _MINE in files_after_a_landing(f"call-{failing}-fails"), asked[failing]


def test_only_the_user_can_read_what_the_shown_command_copies(
    run: _Run, home: Path, messages: list[str]
) -> None:
    run.commit(run.main, ".env")
    run.commit(run.root, "own.txt")
    run.write(run.root, ".env")
    (run.root / ".env").chmod(0o644)
    run.land()
    (named,) = [message for message in messages if "are replaced" in message]
    command = _command_in(named)

    assert _run_it(f"umask 0; {command}", home) == 0

    assert _new_folder(command, home).stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("fails", ["while saving", "while taking it away"])
def test_a_file_that_keeps_its_place_is_named_once(
    run: _Run, messages: list[str], monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    run.commit(run.main, "notes.txt")
    run.commit(run.root, "own.txt")
    run.write(run.root, "notes.txt")

    def fail(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    name = "copy_whole_file" if fails == "while saving" else "_is_the_saved_version"
    with monkeypatch.context() as broken:
        broken.setattr(saved_local_files, name, fail)
        run_rebase_or_merge(run.root, "main", None)
        run_rebase_or_merge(run.root, "main", None)

    assert len([message for message in messages if "No space left on device" in message]) == 1
    assert (run.root / "notes.txt").read_text(encoding="utf-8") == _MINE

    run_rebase_or_merge(run.root, "main", None)

    assert (run.root / "notes.txt").read_text(encoding="utf-8") == _LANDED


def _killed_while_taking_away(run: _Run) -> Path:
    run.commit(run.main, "notes.txt")
    run.commit(run.root, "own.txt")
    run.write(run.root, "notes.txt")
    save_files(run.root, ["notes.txt"])
    return (run.root / "notes.txt").rename(run.root / f".ralph-aside-{uuid4().hex}")


@pytest.mark.parametrize("meanwhile", ["nothing", "a newer file", "the aside was edited"])
def test_what_a_kill_left_behind_is_put_right_at_a_later_start(
    run: _Run, messages: list[str], meanwhile: str
) -> None:
    aside = _killed_while_taking_away(run)
    notes = run.root / "notes.txt"
    if meanwhile == "a newer file":
        notes.write_text("newer\n", encoding="utf-8")
    if meanwhile == "the aside was edited":
        aside.write_text("edited\n", encoding="utf-8")

    _start(run)

    assert list(run.root.glob(".ralph-aside-*")) == []
    compared = [message for message in messages if "notes.txt: compare with" in message]
    if meanwhile == "nothing":
        assert notes.read_text(encoding="utf-8") == _MINE
        assert compared == []
    if meanwhile == "a newer file":
        assert notes.read_text(encoding="utf-8") == "newer\n"
        assert len(compared) == 1
    if meanwhile == "the aside was edited":
        kept = Path(run.git("rev-parse", "--absolute-git-dir")) / "ralph-moved-away" / aside.name
        assert kept.read_text(encoding="utf-8") == "edited\n"
        assert any(str(kept) in message for message in messages)


_KILLED_WHILE_MOVING = """
import os, signal, sys
from pathlib import Path
from ralph.git import saved_local_files
from ralph.pipeline.auto_integrate_rebase_merge import run_rebase_or_merge

root = Path(sys.argv[1])
rename = os.rename
if sys.argv[2]:
    saved_local_files.on_one_disk = lambda *_places: False

def rename_and_die(source, target, **kwargs):
    rename(source, target, **kwargs)
    if Path(str(source)) == root / ".env":
        os.kill(os.getpid(), signal.SIGKILL)

os.rename = rename_and_die
run_rebase_or_merge(root, "main", None)
"""


@pytest.mark.parametrize("other_disk", [False, True])
@pytest.mark.parametrize("started_again", [False, True])
def test_a_kill_while_an_ignored_file_is_moved_puts_nothing_into_a_commit(
    run: _Run, monkeypatch: pytest.MonkeyPatch, started_again: bool, other_disk: bool
) -> None:
    if other_disk:
        monkeypatch.setattr(saved_local_files, "on_one_disk", lambda *_places: False)
    run.write(run.root, ".gitignore", ".env\n.agent/\n")
    run.git("add", "-A")
    run.git("commit", "-qm", "ignore")
    run.commit(run.main, ".env", "example\n")
    run.write(run.root, ".env")
    (run.root / ".env").chmod(0o600)
    killed = subprocess.run(
        [sys.executable, "-c", _KILLED_WHILE_MOVING, str(run.root), "other" * other_disk],
        check=False,
        capture_output=True,
        timeout=50,
    )
    assert killed.returncode == -signal.SIGKILL
    assert not (run.root / ".env").exists()

    if started_again:
        _start(run)
    run.git("add", "--all")
    stage_all(run.root)

    assert run.git("diff", "--cached", "--name-only") == ""
    assert (run.root / ".env").exists() is started_again
    if started_again:
        assert (run.root / ".env").stat().st_mode & 0o777 == 0o600


def _start(run: _Run) -> None:
    config = UnifiedConfig.model_validate({"general": {"auto_integrate_target": "main"}})
    recover_interrupted_integration(WorkspaceScope(run.root), config, lambda: None)


def test_a_start_names_the_first_saved_files(run: _Run, messages: list[str]) -> None:
    names = [f"notes-{number}.txt" for number in range(7)]
    for name in names:
        run.commit(run.main, name)
        run.write(run.root, name)
    run.commit(run.root, "own.txt")
    run.land()
    messages.clear()

    name_saved_files(run.root)

    (line,) = messages
    assert ", ".join(names[:5]) + " and 2 more" in line
