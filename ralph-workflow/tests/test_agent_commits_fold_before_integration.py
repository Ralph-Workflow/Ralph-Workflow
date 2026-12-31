from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git.operations import create_commit, stage_files
from ralph.git.scoped_auto_commit import ScopedCommitStatus, commit_deterministic_writes
from ralph.phases.agent_commit_fold import (
    AGENT_COMMIT_SUBJECTS_PATH,
    AGENT_WORK_BASE_REF,
    FOLDED_AGENT_COMMITS_PREFIX,
    fold_agent_commits,
    fold_agent_commits_before_integration,
    forget_agent_work,
    mark_agent_work_started,
)
from ralph.pipeline.auto_integrate import auto_integrate_on_phase_transition
from ralph.pipeline.auto_integrate_planning import integrate_before_planning
from ralph.pipeline.rebase_state import RebaseState
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

pytestmark = [pytest.mark.timeout_seconds(20), pytest.mark.subprocess_e2e]

_FIRST_FOLD = f"{FOLDED_AGENT_COMMITS_PREFIX}/000001"


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ("git", *args), cwd=root, text=True, capture_output=True, check=False, timeout=30
    )
    assert done.returncode == 0, f"git {' '.join(args)}: {done.stderr}"
    return done.stdout.strip()


def _write(root: Path, name: str, text: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")


def _plain_commit(root: Path, name: str, subject: str) -> str:
    _write(root, name, f"{subject}\n")
    _git(root, "add", "--", name)
    _git(root, "commit", "-q", "-m", subject)
    return _git(root, "rev-parse", "HEAD")


def _ralph_commit(root: Path, name: str, subject: str) -> str:
    _write(root, name, f"{subject}\n")
    _git(root, "add", "--", name)
    sha = create_commit(root, subject, expected_head=_git(root, "rev-parse", "HEAD")).sha
    assert sha == _git(root, "rev-parse", "HEAD")
    return sha


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    primary = tmp_path / "primary"
    primary.mkdir()
    _git(primary, "init", "-q", "-b", "main")
    for key, value in (("user.name", "T"), ("user.email", "t@example.com"), ("gc.auto", "0")):
        _git(primary, "config", key, value)
    _write(primary, "app/a.txt", "a\n")
    _write(primary, "app/gone.txt", "gone\n")
    _write(primary, "app/dirty.txt", "clean\n")
    _write(primary, ".gitignore", ".agent/\n")
    _git(primary, "add", "-A")
    _git(primary, "commit", "-q", "-m", "seed")
    _git(tmp_path, "init", "-q", "--bare", "origin.git")
    _git(primary, "remote", "add", "origin", str(tmp_path / "origin.git"))
    _git(primary, "push", "-q", "origin", "main")
    root = tmp_path / "wt"
    _git(primary, "worktree", "add", "-q", "-b", "wt-b", str(root), "main")
    _ralph_commit(root, "app/reviewed.txt", "feat: reviewed work")
    _ralph_commit(root, "skills/s.md", "chore(skills): sync baseline bundle")
    _git(primary, "merge", "-q", "--ff-only", "wt-b")
    _git(primary, "push", "-q", "origin", "main")
    return root


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(seen.append, level="WARNING", format="{message}")
    yield seen
    logger.remove(sink)


def _config() -> UnifiedConfig:
    return UnifiedConfig.model_validate(
        {
            "general": {
                "auto_integrate_enabled": True,
                "auto_integrate_target": "main",
                "auto_integrate_remote_enabled": True,
            }
        }
    )


def _phase_transition(root: Path) -> None:
    auto_integrate_on_phase_transition(_config(), WorkspaceScope(root), RebaseState())


def _before_planning(root: Path) -> None:
    integrate_before_planning(
        _config(),
        WorkspaceScope(root),
        RebaseState(),
        conflict_resolver=None,
        rebase_stop_resolver=None,
    )


def _published(root: Path) -> str:
    return _git(root.parent / "origin.git", "rev-parse", "main")


def _agent_sequence(root: Path) -> str:
    _plain_commit(root, "app/one.txt", "feat(play): first agent step")
    script = root / "app" / "run.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    (root / "app" / "link").symlink_to("a.txt")
    _git(root, "add", "-A")
    _git(root, "rm", "-q", "app/gone.txt")
    _git(root, "commit", "-q", "-m", "feat(play): second agent step")
    return _plain_commit(root, "app/a.txt", "fix(play): third agent step")


@pytest.mark.parametrize("seam", [_phase_transition, _before_planning])
@pytest.mark.parametrize("dirty", [False, True])
def test_agent_commits_wait_for_the_commit_review_instead_of_being_pushed(
    checkout: Path, seam: Callable[[Path], None], dirty: bool
) -> None:
    before = _git(checkout, "rev-parse", "HEAD")
    mark_agent_work_started(checkout)
    tip = _agent_sequence(checkout)
    if dirty:
        _write(checkout, "app/dirty.txt", "half done\n")
        _write(checkout, "app/untracked.txt", "new\n")
    tip_tree = _git(checkout, "rev-parse", f"{tip}^{{tree}}")

    seam(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == before
    assert _git(checkout, "rev-parse", "main") == before
    assert _published(checkout) == before
    assert _git(checkout, "write-tree") == tip_tree
    assert (checkout / "app/run.sh").stat().st_mode & 0o111
    assert (checkout / "app/link").is_symlink()
    assert not (checkout / "app/gone.txt").exists()
    unstaged = _git(checkout, "diff", "--name-only")
    untracked = _git(checkout, "ls-files", "--others", "--exclude-standard")
    assert (unstaged, untracked) == (("app/dirty.txt", "app/untracked.txt") if dirty else ("", ""))
    assert _git(checkout, "rev-parse", _FIRST_FOLD) == tip
    subjects = (checkout / AGENT_COMMIT_SUBJECTS_PATH).read_text(encoding="utf-8")
    positions = [subjects.index(f"{step} agent step") for step in ("first", "second", "third")]
    assert positions == sorted(positions)


def test_ralph_commits_of_the_phase_still_land_while_the_agents_are_folded(checkout: Path) -> None:
    mark_agent_work_started(checkout)
    own = _ralph_commit(checkout, "skills/t.md", "chore(skills): sync baseline bundle")
    _plain_commit(checkout, "app/one.txt", "feat: agent step")

    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == own
    assert _published(checkout) == own


def test_a_ralph_commit_on_top_is_never_folded(checkout: Path) -> None:
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "app/one.txt", "feat: agent step")
    own = _ralph_commit(checkout, "skills/t.md", "chore(skills): sync baseline bundle")

    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == own
    assert _published(checkout) == own


def test_commits_made_before_the_agents_started_are_never_folded(checkout: Path) -> None:
    earlier = _plain_commit(checkout, "app/person.txt", "docs: a person wrote this")
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "app/one.txt", "feat: agent step")

    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == earlier
    assert _published(checkout) == earlier


def test_commits_made_after_the_phase_was_checked_are_never_folded(checkout: Path) -> None:
    mark_agent_work_started(checkout)
    _phase_transition(checkout)
    later = _plain_commit(checkout, "app/person.txt", "docs: a person wrote this")

    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == later
    assert _published(checkout) == later


def test_a_new_run_leaves_the_commits_of_an_earlier_run_alone(checkout: Path) -> None:
    mark_agent_work_started(checkout)
    earlier = _plain_commit(checkout, "app/one.txt", "feat: earlier run")
    forget_agent_work(checkout)

    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == earlier


@pytest.mark.parametrize("where", ["origin", "local-target"])
def test_published_agent_commits_are_never_folded(checkout: Path, where: str) -> None:
    mark_agent_work_started(checkout)
    landed = _plain_commit(checkout, "app/one.txt", "feat: already landed")
    if where == "origin":
        _git(checkout, "push", "-q", "origin", "HEAD:main")
    else:
        _git(checkout.parent / "primary", "merge", "-q", "--ff-only", "wt-b")
    _plain_commit(checkout, "app/two.txt", "feat: not landed yet")

    assert fold_agent_commits_before_integration(checkout, "main") == 1

    assert _git(checkout, "rev-parse", "HEAD") == landed


def test_commits_of_others_below_the_agents_are_never_folded(checkout: Path) -> None:
    mark_agent_work_started(checkout)
    primary = checkout.parent / "primary"
    others = _plain_commit(primary, "app/other.txt", "feat: another worktree")
    _git(checkout, "merge", "-q", "--ff-only", "main")
    _plain_commit(checkout, "app/one.txt", "feat: agent step")

    assert fold_agent_commits_before_integration(checkout, None) == 1

    assert _git(checkout, "rev-parse", "HEAD") == others


def test_an_amended_ralph_commit_keeps_the_original(checkout: Path) -> None:
    own = _ralph_commit(checkout, "app/own.txt", "feat: reviewed but not landed")
    mark_agent_work_started(checkout)
    _write(checkout, "app/own.txt", "amended\n")
    _git(checkout, "commit", "-q", "-a", "--amend", "--no-edit")
    tree = _git(checkout, "rev-parse", "HEAD^{tree}")

    assert fold_agent_commits_before_integration(checkout, "main") == 1

    assert _git(checkout, "rev-parse", "HEAD") == own
    assert _git(checkout, "write-tree") == tree


def test_commits_rebased_onto_a_moved_target_are_left_as_they_are(checkout: Path) -> None:
    _ralph_commit(checkout, "app/own.txt", "feat: reviewed but not landed")
    mark_agent_work_started(checkout)
    _plain_commit(checkout.parent / "primary", "app/other.txt", "feat: another worktree")
    _git(checkout, "reset", "-q", "--hard", "main")
    replayed = _plain_commit(checkout, "app/own.txt", "feat: replayed on the target")

    assert fold_agent_commits_before_integration(checkout, "main") == 0

    assert _git(checkout, "rev-parse", "HEAD") == replayed


def test_the_agents_starting_again_keep_the_first_start(checkout: Path) -> None:
    before = _git(checkout, "rev-parse", "HEAD")
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "app/one.txt", "feat: before the kill")
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "app/two.txt", "feat: after the resume")

    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == before


def test_a_kill_right_after_the_branch_moved_loses_nothing(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _git(checkout, "rev-parse", "HEAD")
    mark_agent_work_started(checkout)
    tip = _agent_sequence(checkout)

    def killed(_root: Path) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr("ralph.phases.agent_commit_fold.forget_agent_work", killed)
        with pytest.raises(KeyboardInterrupt):
            _phase_transition(checkout)
    mark_agent_work_started(checkout)
    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == before
    assert _git(checkout, "write-tree") == _git(checkout, "rev-parse", f"{tip}^{{tree}}")
    assert _git(checkout, "rev-parse", _FIRST_FOLD) == tip
    subjects = (checkout / AGENT_COMMIT_SUBJECTS_PATH).read_text(encoding="utf-8")
    assert subjects.count("first agent step") == 1


def test_a_failed_fold_integrates_as_before_and_warns(checkout: Path, warnings: list[str]) -> None:
    mark_agent_work_started(checkout)
    tip = _plain_commit(checkout, "app/one.txt", "feat: agent step")
    _git(checkout, "update-ref", f"{_FIRST_FOLD}/in-the-way", "HEAD")

    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == tip
    assert _published(checkout) == tip
    assert any("Could not fold" in message for message in warnings)


def test_the_commit_review_folds_only_the_agents_part(checkout: Path) -> None:
    earlier = _plain_commit(checkout, "app/person.txt", "docs: a person wrote this")
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "app/one.txt", "feat: agent step")

    assert fold_agent_commits(checkout) == 1

    assert _git(checkout, "rev-parse", "HEAD") == earlier


def test_a_later_look_of_the_commit_review_folds_nothing_more(checkout: Path) -> None:
    earlier = _plain_commit(checkout, "app/person.txt", "docs: a person wrote this")
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "app/one.txt", "feat: agent step")

    assert [fold_agent_commits(checkout), fold_agent_commits(checkout)] == [1, 0]

    assert _git(checkout, "rev-parse", "HEAD") == earlier


def test_skill_files_synced_after_a_resume_leave_the_folded_work_staged(checkout: Path) -> None:
    mark_agent_work_started(checkout)
    tip = _agent_sequence(checkout)
    assert fold_agent_commits_before_integration(checkout, "main") == 3
    _write(checkout, "skills/new.md", "new\n")

    result = commit_deterministic_writes(
        checkout,
        paths=("skills/new.md",),
        pre_contents={"skills/new.md": None},
        subject="chore(skills): sync baseline bundle",
        create_commit_fn=create_commit,
        stage_fn=stage_files,
    )

    assert result.status is ScopedCommitStatus.CREATED
    assert _git(checkout, "show", "--format=", "--name-only", "HEAD") == "skills/new.md"
    assert _git(checkout, "diff", "--cached", "--raw", "--no-renames", tip) == _git(
        checkout, "diff", "--raw", "--no-renames", tip, "HEAD", "--", "skills/new.md"
    )


@pytest.mark.parametrize("who", ["author", "committer"])
def test_a_commit_with_another_identity_keeps_its_message_and_author(
    checkout: Path, who: str
) -> None:
    mark_agent_work_started(checkout)
    _write(checkout, "app/person.txt", "by hand\n")
    _git(checkout, "add", "-A")
    subject = "docs: written by hand"
    if who == "author":
        _git(checkout, "commit", "-q", "--author=Pat <pat@example.com>", "-m", subject)
    else:
        _git(
            checkout,
            "-c",
            "user.name=Pat",
            "-c",
            "user.email=pat@example.com",
            "commit",
            "-q",
            "-m",
            subject,
        )
    by_hand = _git(checkout, "rev-parse", "HEAD")
    _plain_commit(checkout, "app/one.txt", "feat: agent step")

    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == by_hand
    assert _published(checkout) == by_hand


def test_a_commit_by_hand_with_the_same_identity_keeps_content_and_original(
    checkout: Path,
) -> None:
    mark_agent_work_started(checkout)
    _write(checkout, "app/person.txt", "by hand\n")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-q", "-m", "docs: written by hand", "-m", "The full reason.")
    by_hand = _git(checkout, "rev-parse", "HEAD")

    _phase_transition(checkout)

    assert (checkout / "app/person.txt").read_text(encoding="utf-8") == "by hand\n"
    assert _git(checkout, "diff", "--cached", "--name-only") == "app/person.txt"
    assert _git(checkout, "rev-parse", _FIRST_FOLD) == by_hand
    message = _git(checkout, "log", "-1", "--format=%an%n%B", _FIRST_FOLD)
    assert message == "T\ndocs: written by hand\n\nThe full reason."


_AWKWARD = {
    "line-separator": "feat: a\u2028b",
    "next-line": "feat: a\u0085b",
    "vertical-tab": "feat: a\x0bb",
    "form-feed": "feat: a\x0cb",
    "file-separator": "feat: a\x1cb",
    "carriage-return": "feat: a\rb",
    "escape": "feat: a\x1b[31mb",
}


@pytest.mark.parametrize("subject", [*_AWKWARD.values()], ids=[*_AWKWARD])
def test_no_character_in_a_subject_stops_the_fold(
    checkout: Path, warnings: list[str], subject: str
) -> None:
    before = _git(checkout, "rev-parse", "HEAD")
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "app/one.txt", subject)
    _plain_commit(checkout, "app/two.txt", "feat: next step")

    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == before
    assert _published(checkout) == before
    shown = next(message for message in warnings if message.startswith("Folded 2 "))
    listed = (checkout / AGENT_COMMIT_SUBJECTS_PATH).read_text(encoding="utf-8")
    assert "feat: a" in shown
    assert shown.rstrip("\n").isprintable()
    assert all(line.isprintable() for line in listed.split("\n"))
    assert len(listed.rstrip("\n").split("\n")) == 4


def test_a_subject_that_is_not_utf8_does_not_stop_the_fold(checkout: Path) -> None:
    before = _git(checkout, "rev-parse", "HEAD")
    mark_agent_work_started(checkout)
    message = checkout.parent / "message"
    message.write_bytes(b"feat: caf\xe9")
    _write(checkout, "app/one.txt", "one\n")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-q", "-F", str(message))

    _phase_transition(checkout)

    assert _git(checkout, "rev-parse", "HEAD") == before


def _stopped(root: Path, *args: str) -> None:
    done = subprocess.run(
        ("git", *args), cwd=root, text=True, capture_output=True, check=False, timeout=30
    )
    assert done.returncode != 0, done.stdout


@pytest.mark.parametrize("operation", ["rebase", "cherry-pick", "revert"])
def test_a_resolved_conflict_of_an_unfinished_operation_is_not_folded_away(
    checkout: Path, warnings: list[str], operation: str
) -> None:
    mark_agent_work_started(checkout)
    if operation == "revert":
        reverted = _plain_commit(checkout, "app/a.txt", "feat: first text")
        _plain_commit(checkout, "app/b.txt", "feat: between")
        _plain_commit(checkout, "app/a.txt", "feat: second text")
        _stopped(checkout, "revert", "--no-edit", reverted, "HEAD~1")
    else:
        primary = checkout.parent / "primary"
        other = _plain_commit(primary, "app/a.txt", "feat: other side")
        later = _plain_commit(primary, "app/a.txt", "feat: other side again")
        _plain_commit(checkout, "app/b.txt", "feat: agent step")
        _plain_commit(checkout, "app/a.txt", "feat: agent side")
        _plain_commit(checkout, "app/c.txt", "feat: agent step after it")
        picked = ("cherry-pick", other, later)
        _stopped(checkout, *(("rebase", "main") if operation == "rebase" else picked))
    _plain_commit(checkout, "app/a.txt", "fix: resolve the conflict")
    resolved = _plain_commit(checkout, "app/d.txt", "fix: a further step")

    assert fold_agent_commits_before_integration(checkout, "main") == 0

    assert _git(checkout, "rev-parse", "HEAD") == resolved
    assert _git(checkout, "rev-parse", AGENT_WORK_BASE_REF)
    assert any(operation in message and "is unfinished" in message for message in warnings)


def test_an_unfinished_operation_without_agent_commits_keeps_the_start(checkout: Path) -> None:
    mark_agent_work_started(checkout)
    _plain_commit(checkout.parent / "primary", "app/a.txt", "feat: other side")
    _plain_commit(checkout, "app/a.txt", "feat: agent side")
    _stopped(checkout, "rebase", "main")

    assert fold_agent_commits_before_integration(checkout, "main") == 0
    _git(checkout, "rebase", "--abort")

    assert fold_agent_commits_before_integration(checkout, "main") == 1


def test_a_fold_names_the_commits_and_a_command_that_shows_the_originals(
    checkout: Path, warnings: list[str]
) -> None:
    mark_agent_work_started(checkout)
    first = _plain_commit(checkout, "app/one.txt", "feat: first step")
    second = _plain_commit(checkout, "app/two.txt", f"feat: {'long ' * 40}")

    _phase_transition(checkout)

    (shown,) = [message for message in warnings if message.startswith("Folded ")]
    assert shown.startswith("Folded 2 commit(s)")
    assert f"{first[:7]}" in shown
    assert f"{second[:7]}" in shown
    assert "long " * 20 not in shown
    command = shown.rpartition("Originals: git ")[2].split()
    assert _git(checkout, *command, "--format=%H").split() == [second, first]


def test_the_originals_of_earlier_folds_stay_up_to_a_limit(checkout: Path) -> None:
    tips = []
    for number in range(22):
        mark_agent_work_started(checkout)
        tips.append(_plain_commit(checkout, "app/one.txt", f"feat: step {number}"))
        assert fold_agent_commits_before_integration(checkout, "main") == 1

    kept = _git(
        checkout, "for-each-ref", "--format=%(objectname)", f"{FOLDED_AGENT_COMMITS_PREFIX}/"
    )
    assert kept.split() == tips[-20:]


@pytest.mark.parametrize("amended", [False, True], ids=["plain", "amended"])
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("grep.patternType", "extended"),
        ("grep.patternType", "perl"),
        ("grep.patternType", "fixed"),
        ("grep.extendedRegexp", "true"),
    ],
)
def test_the_search_settings_of_the_user_do_not_stop_the_fold(
    checkout: Path, key: str, value: str, amended: bool
) -> None:
    _git(checkout, "config", key, value)
    before = _git(checkout, "rev-parse", "HEAD")
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "app/one.txt", "feat: agent step")
    if amended:
        _git(checkout, "commit", "-q", "--amend", "-m", "feat: agent step, amended")

    assert fold_agent_commits_before_integration(checkout, "main") == 1

    assert _git(checkout, "rev-parse", "HEAD") == before
