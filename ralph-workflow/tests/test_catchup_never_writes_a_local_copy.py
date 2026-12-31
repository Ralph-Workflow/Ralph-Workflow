from __future__ import annotations

import json
import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.pipeline.auto_integrate_catchup import (
    CATCHUP_DEFERRED_LOCAL_EDITS,
    CATCHUP_FAST_FORWARDED,
    CATCHUP_GIT_UNANSWERED,
    AgentPhaseActivity,
    attempt_catchup_fast_forward,
    settle_interrupted_catchup,
)
from ralph.pipeline.run_loop import run_auto_integrate_recovery_preamble
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_LANDED = "landed\n"
_LATE = "written just now\n"
_MERGE = '*"merge --ff-only"*'


class _Checkout:
    def __init__(self, base: Path, git: str) -> None:
        self.root = base / "project"
        self._git = git
        self._shim = base / "bin" / "git"
        self.calls = base / "calls"
        self.root.mkdir()
        self._shim.parent.mkdir()
        self.git("init", "-qb", "main")
        self.git("config", "user.name", "Ralph Test")
        self.git("config", "user.email", "test@ralph.internal")
        self.when()

    def git(self, *args: str) -> str:
        done = subprocess.run(
            [self._git, *args],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
        return done.stdout.strip()

    def when(self, pattern: str = "", action: str = "") -> None:
        rule = f'case "$*" in {pattern}) {action};; esac' if pattern else ""
        self._shim.write_text(
            f'#!/bin/sh\necho "$*" >> {self.calls}\n{rule}\nexec {self._git} "$@"\n',
            encoding="utf-8",
        )
        self._shim.chmod(0o755)
        self.calls.write_text("", encoding="utf-8")

    def write(self, name: str, text: str | None) -> None:
        if text is None:
            (self.root / name).unlink()
        else:
            (self.root / name).write_text(text, encoding="utf-8")

    def text(self, name: str) -> str | None:
        path = self.root / name
        return path.read_text(encoding="utf-8") if path.exists() else None

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def subject(self) -> str:
        return self.git("log", "-1", "--format=%s")

    def entry(self, name: str) -> str:
        return self.git("ls-files", "-s", "--", name)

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
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Checkout:
    import shutil

    git = shutil.which("git")
    assert git is not None
    made = _Checkout(tmp_path, git)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    return made


_KINDS: dict[str, tuple[str, str | None]] = {
    "changed": ("f.txt", _LANDED),
    "added": ("new.txt", _LANDED),
    "deleted": ("f.txt", None),
}


def _behind(checkout: _Checkout, kind: str) -> tuple[str, str | None]:
    name, landed = _KINDS[kind]
    checkout.write("f.txt", "old\n")
    checkout.write("other.txt", "old\n")
    checkout.commit("base")
    checkout.git("branch", "feature")
    checkout.write(name, landed)
    checkout.write("other.txt", "new\n")
    checkout.commit("landed")
    checkout.git("checkout", "-q", "feature")
    return name, landed


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_matching_copy_lets_the_fast_forward_pass(checkout: _Checkout, kind: str) -> None:
    name, landed = _behind(checkout, kind)
    checkout.write(name, landed)

    assert checkout.tick() == CATCHUP_FAST_FORWARDED
    assert checkout.subject() == "landed"
    assert checkout.text(name) == landed
    assert checkout.git("status", "--porcelain", "--untracked-files=no") == ""


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_file_written_right_before_the_fast_forward_keeps_its_text(
    checkout: _Checkout, kind: str
) -> None:
    name, landed = _behind(checkout, kind)
    checkout.write(name, landed)
    before = checkout.entry(name)
    checkout.when(_MERGE, f"printf '{_LATE[:-1]}\\n' > {checkout.root / name}")

    outcome = checkout.tick()

    assert checkout.text(name) == _LATE
    assert (outcome == CATCHUP_FAST_FORWARDED) is (kind != "deleted")
    if kind == "deleted":
        assert checkout.entry(name) == before
        assert checkout.git("diff", "--cached", "--name-only") == ""


@pytest.mark.parametrize("failure", ["exit 124", "exit 128", "kill -9 $$"])
@pytest.mark.parametrize(
    "pattern",
    [
        "*diff-tree*",
        '*"diff --name-status"*',
        '*"diff --cached"*',
        '*"ls-files --others"*',
        '*"ls-files -s"*',
        "*hash-object*",
    ],
)
def test_without_an_answer_from_git_nothing_moves_and_the_next_tick_tries_again(
    checkout: _Checkout, pattern: str, failure: str
) -> None:
    name, _ = _behind(checkout, "deleted")
    checkout.write(name, _LANDED)
    checkout.write("other.txt", "new\n")
    if "hash" in pattern:
        checkout.write(name, None)
    before = checkout.git("status", "--porcelain", "--untracked-files=no")
    checkout.when(pattern, failure)

    assert "git did not say" in checkout.tick()
    assert checkout.subject() == "base"
    assert checkout.git("status", "--porcelain", "--untracked-files=no") == before
    assert "merge --ff-only" not in checkout.calls.read_text(encoding="utf-8")

    checkout.when()
    checkout.write("other.txt", "new\n")
    if checkout.text(name) is not None:
        checkout.write(name, None)
    assert checkout.tick() == CATCHUP_FAST_FORWARDED


def test_an_edit_stays_when_every_hash_fails(checkout: _Checkout) -> None:
    name, _ = _behind(checkout, "deleted")
    checkout.write(name, "my edit\n")
    checkout.when("*hash-object*", "exit 124")

    assert checkout.tick() != CATCHUP_FAST_FORWARDED
    assert checkout.text(name) == "my edit\n"


@pytest.mark.parametrize("staged", ["nothing", "incoming", "removed"])
def test_a_failed_fast_forward_gives_back_what_was_staged(checkout: _Checkout, staged: str) -> None:
    name, landed = _behind(checkout, "deleted" if staged == "removed" else "changed")
    checkout.write(name, landed)
    if staged != "nothing":
        checkout.git("add", "-A", "--", name)
    before = checkout.git("ls-files", "-s")
    checkout.when(_MERGE, "exit 1")

    assert checkout.tick() != CATCHUP_FAST_FORWARDED
    assert checkout.git("ls-files", "-s") == before
    assert checkout.text(name) == landed
    assert not (checkout.root / ".git" / "ralph-catchup-index.json").exists()


def test_a_promised_file_is_left_alone(checkout: _Checkout) -> None:
    _behind(checkout, "added")
    checkout.git("checkout", "-q", "main")
    checkout.write("empty.txt", "")
    checkout.commit("landed empty")
    checkout.git("checkout", "-q", "feature")
    checkout.write("empty.txt", "")
    checkout.git("add", "-N", "empty.txt")

    assert checkout.tick() == CATCHUP_DEFERRED_LOCAL_EDITS
    assert checkout.git("diff", "--name-status") == "A\tempty.txt"


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_another_staged_version_is_an_edit_even_beside_a_matching_file(
    checkout: _Checkout, kind: str
) -> None:
    name, landed = _behind(checkout, kind)
    checkout.write(name, "only staged\n")
    checkout.git("add", name)
    checkout.write(name, landed)

    assert checkout.tick() == CATCHUP_DEFERRED_LOCAL_EDITS
    assert checkout.git("show", f":{name}") == "only staged"
    assert checkout.text(name) == landed


def test_a_version_staged_after_the_check_puts_the_tick_off(checkout: _Checkout) -> None:
    name, landed = _behind(checkout, "changed")
    checkout.write(name, landed)
    git = checkout._git
    stage = (
        f"[ -e {checkout.root}/.staged ] || {{ touch {checkout.root}/.staged; "
        f"printf 'mine\\n' > {checkout.root / name}; {git} add {name}; }}"
    )
    checkout.when("*hash-object*", f'out=$({git} "$@"); {stage}; echo "$out"; exit 0')

    assert checkout.tick() != CATCHUP_FAST_FORWARDED
    assert checkout.git("show", f":{name}") == "mine"
    assert checkout.subject() == "base"


def _kill_between_index_and_merge(checkout: _Checkout, name: str) -> str:
    before = checkout.entry(name)
    journal = checkout.root / ".git" / "ralph-catchup-index.json"
    checkout.when(_MERGE, f"cp {journal} {journal}.kept; exit 1")
    checkout.tick()
    journal.with_name(f"{journal.name}.kept").rename(journal)
    checkout.when()
    checkout.git("add", "-A", "--", name)
    assert checkout.entry(name) != before
    return before


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_start_after_a_kill_takes_the_staged_copies_back(checkout: _Checkout, kind: str) -> None:
    name, landed = _behind(checkout, kind)
    checkout.write(name, landed)
    before = _kill_between_index_and_merge(checkout, name)

    settle_interrupted_catchup(checkout.root)

    assert checkout.entry(name) == before
    assert checkout.text(name) == landed
    assert checkout.git("diff", "--cached", "--name-only") == ""
    assert checkout.tick() == CATCHUP_FAST_FORWARDED


def test_a_start_after_a_kill_keeps_what_was_staged_since(checkout: _Checkout) -> None:
    name, landed = _behind(checkout, "changed")
    checkout.write(name, landed)
    _kill_between_index_and_merge(checkout, name)
    checkout.write(name, "mine\n")
    checkout.git("add", name)

    settle_interrupted_catchup(checkout.root)

    assert checkout.git("show", f":{name}") == "mine"


def test_a_start_without_an_answer_keeps_the_record(checkout: _Checkout) -> None:
    name, landed = _behind(checkout, "changed")
    checkout.write(name, landed)
    before = _kill_between_index_and_merge(checkout, name)
    checkout.when('*"diff --cached"*', "exit 124")

    settle_interrupted_catchup(checkout.root)
    assert checkout.entry(name) != before

    checkout.when()
    settle_interrupted_catchup(checkout.root)
    assert checkout.entry(name) == before


def test_a_run_start_takes_the_staged_copies_back(checkout: _Checkout) -> None:
    name, landed = _behind(checkout, "changed")
    checkout.write(name, landed)
    before = _kill_between_index_and_merge(checkout, name)

    run_auto_integrate_recovery_preamble(
        WorkspaceScope(root=checkout.root, allowed_roots=[checkout.root])
    )

    assert checkout.entry(name) == before


@pytest.mark.parametrize("unanswered", ["update-index", "ls-files -s"])
def test_a_tick_after_a_kill_first_settles_the_record(checkout: _Checkout, unanswered: str) -> None:
    name, landed = _behind(checkout, "changed")
    checkout.write(name, landed)
    before = _kill_between_index_and_merge(checkout, name)
    once = checkout.root.parent / "once"
    checkout.when(f'*"{unanswered}"*', f"[ -e {once} ] || {{ touch {once}; exit 124; }}")

    assert checkout.tick() == CATCHUP_GIT_UNANSWERED
    assert checkout.subject() == "base"

    checkout.write(name, "mine\n")
    assert checkout.tick() == CATCHUP_DEFERRED_LOCAL_EDITS
    assert checkout.entry(name) == before
    assert checkout.text(name) == "mine\n"


def test_a_broken_record_does_not_stop_the_catchup(checkout: _Checkout) -> None:
    _behind(checkout, "changed")
    journal = checkout.root / ".git" / "ralph-catchup-index.json"
    journal.write_text(json.dumps([1]), encoding="utf-8")

    assert checkout.tick() == CATCHUP_FAST_FORWARDED
    assert not journal.exists()


@pytest.mark.parametrize("moment", ["during the check", "after the check"])
def test_an_index_locked_by_the_agent_puts_the_tick_off(checkout: _Checkout, moment: str) -> None:
    name, landed = _behind(checkout, "changed")
    checkout.write(name, landed)
    lock = checkout.root / ".git" / "index.lock"
    before = checkout.entry(name)
    if moment == "during the check":
        checkout.when("*hash-object*", f"touch {lock}")
    else:
        checkout.when(
            '*"ls-files -s"*', f"[ $(grep -c 'ls-files -s' {checkout.calls}) = 2 ] && touch {lock}"
        )

    outcome = checkout.tick()

    assert "using the index" in outcome
    assert lock.exists()
    assert "update-index" not in checkout.calls.read_text(encoding="utf-8")
    assert checkout.entry(name) == before
    assert checkout.text(name) == landed
    lock.unlink()
    checkout.when()
    assert checkout.tick() == CATCHUP_FAST_FORWARDED


def test_a_busy_index_never_counts_as_an_attempt(checkout: _Checkout) -> None:
    name, landed = _behind(checkout, "changed")
    checkout.write(name, landed)
    lock = checkout.root / ".git" / "index.lock"
    for _ in range(4):
        checkout.when(
            '*"ls-files -s"*', f"[ $(grep -c 'ls-files -s' {checkout.calls}) = 2 ] && touch {lock}"
        )
        assert "using the index" in checkout.tick()
        lock.unlink()
    checkout.when()

    assert checkout.tick() == CATCHUP_FAST_FORWARDED
    assert checkout.text(name) == landed


def test_a_catchup_that_gave_up_leaves_the_index_alone(checkout: _Checkout) -> None:
    name, landed = _behind(checkout, "changed")
    checkout.write(name, landed)
    checkout.when("*--ff-only*", "exit 1")
    assert [checkout.tick().partition(":")[0] for _ in range(2)] == ["failed"] * 2
    checkout.when()

    assert checkout.tick().startswith("ladder:")
    assert "--index-info" not in checkout.calls.read_text(encoding="utf-8")


def test_a_lock_taken_just_before_the_index_is_set_counts_as_busy(checkout: _Checkout) -> None:
    name, landed = _behind(checkout, "changed")
    checkout.write(name, landed)
    lock = checkout.root / ".git" / "index.lock"
    checkout.when("*--index-info*", f"touch {lock}")

    assert "using the index" in checkout.tick()

    lock.unlink()
    checkout.when()
    assert checkout.tick() == CATCHUP_FAST_FORWARDED


def test_an_index_that_cannot_be_set_names_the_reason(checkout: _Checkout) -> None:
    name, landed = _behind(checkout, "changed")
    checkout.write(name, landed)
    before = checkout.entry(name)
    checkout.when("*--index-info*", "echo 'fatal: No space left on device' >&2; exit 128")

    for _ in range(4):
        outcome = checkout.tick()
        assert "No space left on device" in outcome
        assert "using the index" not in outcome
    assert checkout.entry(name) == before
    assert checkout.text(name) == landed
    checkout.when()

    assert checkout.tick() == CATCHUP_FAST_FORWARDED


@pytest.mark.parametrize("trusted", [True, False])
def test_a_copy_with_another_mode_is_an_edit(checkout: _Checkout, trusted: bool) -> None:
    _behind(checkout, "changed")
    checkout.git("checkout", "-q", "main")
    (checkout.root / "f.txt").chmod(0o755)
    checkout.commit("landed as a program")
    checkout.git("checkout", "-q", "feature")
    checkout.git("config", "core.fileMode", str(trusted).lower())
    checkout.write("f.txt", _LANDED)

    checkout.write("f.txt", "mine\n")
    assert checkout.tick() == CATCHUP_DEFERRED_LOCAL_EDITS
    checkout.write("f.txt", _LANDED)
    expected = CATCHUP_DEFERRED_LOCAL_EDITS if trusted else CATCHUP_FAST_FORWARDED
    assert checkout.tick() == expected


@pytest.mark.parametrize("same", [True, False])
def test_a_link_is_compared_by_its_target(checkout: _Checkout, same: bool) -> None:
    _behind(checkout, "changed")
    checkout.git("checkout", "-q", "main")
    (checkout.root / "link").symlink_to("f.txt")
    checkout.commit("landed link")
    checkout.git("checkout", "-q", "feature")
    (checkout.root / "link").symlink_to("f.txt" if same else "other.txt")

    expected = CATCHUP_FAST_FORWARDED if same else CATCHUP_DEFERRED_LOCAL_EDITS
    assert checkout.tick() == expected
    assert str((checkout.root / "link").readlink()) == ("f.txt" if same else "other.txt")


def test_a_link_to_a_matching_file_is_not_a_copy_of_it(checkout: _Checkout) -> None:
    name, _ = _behind(checkout, "added")
    checkout.write("mine.txt", _LANDED)
    (checkout.root / name).symlink_to("mine.txt")

    assert checkout.tick() == CATCHUP_DEFERRED_LOCAL_EDITS
    assert (checkout.root / name).is_symlink()


@pytest.mark.parametrize("by", ["attribute", "setting"])
def test_line_endings_are_compared_as_git_stores_them(checkout: _Checkout, by: str) -> None:
    if by == "attribute":
        checkout.write(".gitattributes", "*.txt text eol=crlf\n")
    else:
        checkout.git("config", "core.autocrlf", "true")
    name, _ = _behind(checkout, "changed")
    (checkout.root / name).write_bytes(b"landed\r\n")

    assert checkout.tick() == CATCHUP_FAST_FORWARDED
    assert (checkout.root / name).read_bytes() == b"landed\r\n"
    assert checkout.git("status", "--porcelain", "--untracked-files=no") == ""


def test_a_file_the_incoming_commit_renames_away_keeps_its_edit(checkout: _Checkout) -> None:
    _behind(checkout, "changed")
    checkout.git("checkout", "-q", "main")
    checkout.git("mv", "f.txt", "moved.txt")
    checkout.commit("landed rename")
    checkout.git("checkout", "-q", "feature")
    checkout.write("f.txt", "my edit\n")

    assert checkout.tick() == CATCHUP_DEFERRED_LOCAL_EDITS
    assert checkout.text("f.txt") == "my edit\n"


def test_the_number_of_git_calls_does_not_grow_with_the_files(checkout: _Checkout) -> None:
    _behind(checkout, "changed")
    checkout.git("checkout", "-q", "main")
    names = [f"many-{number}.txt" for number in range(40)]
    for name in names:
        checkout.write(name, _LANDED)
    checkout.commit("landed many")
    checkout.git("checkout", "-q", "feature")
    for name in names:
        checkout.write(name, _LANDED)
    checkout.when()

    assert checkout.tick() == CATCHUP_FAST_FORWARDED
    assert len(checkout.calls.read_text(encoding="utf-8").splitlines()) < len(names)
