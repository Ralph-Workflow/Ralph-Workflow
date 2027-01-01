from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git import git_command_queue
from ralph.git.merge import WORKTREE_NOT_CHECKED_OUT, WORKTREE_QUERY_FAILED, worktree_lookup
from ralph.pipeline import auto_integrate_ff, auto_integrate_remote_reconcile
from ralph.pipeline.auto_integrate import auto_integrate_after_commit
from ralph.pipeline.auto_integrate_record import read_record
from ralph.pipeline.auto_integrate_recovery import recover_incomplete_integration
from ralph.pipeline.integration_ladder import default_git_plumbing
from ralph.pipeline.integration_observation import InProgressKind, read_in_progress_kind
from ralph.pipeline.rebase_state import RebaseState
from ralph.workspace.scope import WorkspaceScope
from tests.test_a_landing_is_pushed_past_a_blocked_checkout import _Project, _ticks

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from ralph.git.git_call_class import GitCallClass
    from ralph.git.git_run_result import GitRunResult
    from ralph.git.rebase.rebase import RebaseResult
    from ralph.git.subprocess_runner import GitRunOptions
    from ralph.pipeline.auto_integrate_record import IntegrationRecord
    from ralph.pipeline.conflict_resolution import RebaseStop

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]


class _DefaultProject(_Project):
    def config(self, *, remote: bool = True) -> UnifiedConfig:
        return UnifiedConfig.model_validate(
            {
                "general": {
                    "auto_integrate_enabled": True,
                    "auto_integrate_remote_enabled": remote,
                    "auto_integrate_target": "main",
                }
            }
        )

    def side_commits(self) -> list[str]:
        self.git(self.main, "checkout", "-qb", "side", "HEAD~1")
        commits = [self.commit(self.main, "side.txt", text) for text in ("one\n", "two\n")]
        self.git(self.main, "checkout", "-q", "main")
        return commits

    def take_ours(self) -> None:
        self.git(self.main, "checkout", "-q", "HEAD", "--", "side.txt")

    def state(self) -> dict[str, str]:
        folder = self.main / ".git"
        names = ("HEAD", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG")
        found = {name: (folder / name).read_text() for name in names if (folder / name).exists()}
        for name in ("rebase-merge", "rebase-apply", "sequencer"):
            for path in sorted((folder / name).rglob("*")):
                found[f"{name}/{path.name}"] = (
                    path.read_text(errors="replace") if path.is_file() else ""
                )
        found["main"] = self.git(self.main, "rev-parse", "main")
        found["status"] = self.git(self.main, "status", "--porcelain")
        found["staged"] = self.git(self.main, "write-tree", check=False)
        return found


def _merge(project: _DefaultProject) -> None:
    project.git(project.main, "merge", "-q", "-s", "ours", "--no-commit", "side")


def _conflicted_merge(project: _DefaultProject) -> None:
    project.git(project.main, "merge", "-q", "side", check=False)


def _cherry_pick(project: _DefaultProject) -> None:
    project.git(project.main, "cherry-pick", "side", check=False)


def _settled_cherry_pick(project: _DefaultProject) -> None:
    _cherry_pick(project)
    project.take_ours()


def _revert(project: _DefaultProject) -> None:
    first = project.git(project.main, "log", "-1", "--format=%H", "--", "side.txt")
    project.commit(project.main, "side.txt", "changed later\n")
    project.git(project.main, "push", "-q", check=False)
    project.git(project.main, "revert", "--no-edit", first, check=False)


def _settled_revert(project: _DefaultProject) -> None:
    _revert(project)
    project.take_ours()


def _am(project: _DefaultProject) -> None:
    patch = project.git(project.main, "format-patch", "-1", "--stdout", "side")
    mail = project.base / "change.patch"
    mail.write_text(patch + "\n", encoding="utf-8")
    project.git(project.main, "am", "-q", str(mail), check=False)


def _rebase(project: _DefaultProject) -> None:
    project.git(project.main, "rebase", "-q", "side", check=False)


def _apply_rebase(project: _DefaultProject) -> None:
    project.git(project.main, "rebase", "-q", "--apply", "side", check=False)


def _bisect(project: _DefaultProject) -> None:
    project.git(project.main, "bisect", "start")


def _running_bisect(project: _DefaultProject) -> None:
    project.git(project.main, "bisect", "start", "HEAD", "HEAD~2")
    assert project.git(project.main, "branch", "--show-current") == ""


def _rest_of_a_series(project: _DefaultProject) -> None:
    project.git(project.main, "cherry-pick", "main..side", check=False)
    project.take_ours()
    project.git(project.main, "commit", "-q", "--allow-empty", "-m", "settled by hand")
    project.git(project.main, "push", "-q", check=False)


_OPERATIONS: dict[str, tuple[Callable[[_DefaultProject], None], str]] = {
    "merge": (_merge, "a merge"),
    "merge with conflicts": (_conflicted_merge, "a merge"),
    "cherry-pick": (_cherry_pick, "a cherry-pick"),
    "settled cherry-pick": (_settled_cherry_pick, "a cherry-pick"),
    "revert": (_revert, "a revert"),
    "settled revert": (_settled_revert, "a revert"),
    "am": (_am, "git am"),
    "rebase": (_rebase, "a rebase"),
    "rebase --apply": (_apply_rebase, "a rebase"),
    "bisect": (_bisect, "a bisect"),
    "running bisect": (_running_bisect, "a bisect"),
    "series": (_rest_of_a_series, "a series of commits"),
}


@pytest.fixture
def project(tmp_path: Path) -> _DefaultProject:
    base = tmp_path / uuid4().hex
    base.mkdir()
    project = _DefaultProject(base)
    project.commit(project.main, "more.txt", "more\n")
    project.commit(project.main, "side.txt", "main\n")
    project.git(project.main, "push", "-q")
    project.git(project.run, "merge", "-q", "--ff-only", "main")
    project.side_commits()
    return project


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    said: list[str] = []
    sink = logger.add(lambda message: said.append(str(message)), level="WARNING")
    yield said
    logger.remove(sink)


@pytest.mark.parametrize("diverged", [False, True])
@pytest.mark.parametrize("operation", sorted(_OPERATIONS))
def test_the_checkout_stays_as_it_is_and_the_commits_reach_origin(
    project: _DefaultProject, warnings: list[str], operation: str, diverged: bool
) -> None:
    if diverged:
        project.commit(project.main, "own.txt", "own\n")
        project.someone_pushes("theirs.txt")
    start, name = _OPERATIONS[operation]
    start(project)
    before = project.state()
    assert before.keys() - {"HEAD", "main", "status", "staged"}
    project.commit(project.run, "work.txt", "landed\n")

    landed = project.land()

    assert project.state() == before
    assert landed.fast_forwarded
    assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")
    assert read_record(project.run) is None
    (told,) = [line for line in warnings if str(project.main) in line]
    assert f"{name} is open there" in told


def test_the_checkout_catches_up_once_the_operation_has_ended(project: _DefaultProject) -> None:
    _merge(project)
    project.commit(project.run, "work.txt", "landed\n")
    project.land()
    project.git(project.main, "merge", "--abort")
    tip = project.commit(project.run, "more.txt", "landed too\n")

    assert project.land().fast_forwarded

    assert project.git(project.main, "rev-parse", "main") == tip
    assert (project.main / "work.txt").exists()


@pytest.mark.parametrize("operation", ["cherry-pick", "rebase", "running bisect"])
def test_without_a_remote_the_landing_waits_and_names_the_operation(
    project: _DefaultProject, warnings: list[str], operation: str
) -> None:
    start, name = _OPERATIONS[operation]
    start(project)
    before = project.state()
    project.commit(project.run, "work.txt", "landed\n")

    landed = project.land(remote=False)
    project.land(remote=False)

    assert project.state() == before
    assert not landed.fast_forwarded
    (told,) = [line for line in warnings if str(project.main) in line]
    assert f"{name} is open there" in told
    assert f"{name} is open in the target's checkout" in (landed.last_reason or "")


@pytest.mark.parametrize(
    ("leftover", "way_out"),
    [
        ("BISECT_LOG", ("bisect", "reset")),
        ("sequencer", ("cherry-pick", "--quit")),
        ("rebase-merge", ("rebase", "--quit")),
        ("MERGE_HEAD", ("merge", "--abort")),
    ],
)
def test_the_named_command_clears_a_stale_leftover(
    project: _DefaultProject, warnings: list[str], leftover: str, way_out: tuple[str, ...]
) -> None:
    path = project.main / ".git" / leftover
    if leftover in {"sequencer", "rebase-merge"}:
        path.mkdir()
    else:
        path.write_text(project.git(project.main, "rev-parse", "HEAD") + "\n", encoding="utf-8")
    project.commit(project.run, "work.txt", "landed\n")

    assert project.land().fast_forwarded
    (told,) = [line for line in warnings if str(project.main) in line]
    assert f"git {' '.join(way_out)}" in told

    project.git(project.main, *way_out)
    tip = project.commit(project.run, "more.txt", "landed too\n")
    assert project.land().fast_forwarded
    assert project.git(project.main, "rev-parse", "main") == tip


@pytest.mark.parametrize("moment", ["git-merge-ff-only", "auto-integrate:reclaim-ref", "record"])
def test_an_operation_that_starts_meanwhile_is_left_alone(
    project: _DefaultProject, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    states: list[dict[str, str]] = []

    def _start() -> None:
        if not states:
            if moment == "record":
                _merge(project)
            else:
                project.git(project.main, "bisect", "start")
            states.append(project.state())

    if moment == "record":
        project.commit(project.main, "own.txt", "own\n")
        project.someone_pushes("theirs.txt")
        write = auto_integrate_remote_reconcile.write_record

        def _written(root: Path, record: IntegrationRecord) -> None:
            write(root, record)
            _start()

        monkeypatch.setattr(auto_integrate_remote_reconcile, "write_record", _written)
    else:
        (project.main / "work.txt").write_text("mine\n", encoding="utf-8")
        real = git_command_queue.route_run_git

        def _route(
            args: Sequence[str],
            *,
            cwd: Path | None,
            label: str,
            options: GitRunOptions | None = None,
            call_class: GitCallClass | None = None,
        ) -> GitRunResult:
            answer = real(args, cwd=cwd, label=label, options=options, call_class=call_class)
            if label == moment:
                _start()
            return answer

        monkeypatch.setattr(git_command_queue, "route_run_git", _route)
    project.commit(project.run, "work.txt", "landed\n")

    assert project.land().fast_forwarded

    assert states == [project.state()]
    assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")


def _left_behind(project: _DefaultProject) -> str:
    project.commit(project.main, "both.txt", "own\n")
    theirs = project.someone_pushes("both.txt")
    project.commit(project.run, "work.txt", "landed\n")

    def _killed(_root: Path, _target: str, _stop: RebaseStop) -> bool:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        project.land(resolver=_killed)
    record = read_record(project.run)
    assert record is not None
    assert record.operation_kind == "target_reconcile"
    assert record.owning_worktree == str(project.main)
    return theirs


def _from_both(root: Path, _target: str, _stop: RebaseStop) -> bool:
    (root / "both.txt").write_text("from both\n", encoding="utf-8")
    return True


def test_a_rebase_that_ralph_left_behind_is_finished(project: _DefaultProject) -> None:
    theirs = _left_behind(project)
    assert (project.main / ".git" / "rebase-merge").exists()

    recover_incomplete_integration(
        WorkspaceScope(project.run), config=project.config(), rebase_stop_resolver=_from_both
    )

    assert not (project.main / ".git" / "rebase-merge").exists()
    assert project.git(project.main, "symbolic-ref", "--short", "HEAD") == "main"
    assert project.git(project.main, "show", "main:both.txt") == "from both"
    project.git(project.main, "merge-base", "--is-ancestor", theirs, "main")

    assert project.land().fast_forwarded
    assert read_record(project.run) is None
    assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")


@pytest.mark.parametrize("operation", ["a merge", "a rebase"])
def test_an_operation_of_the_person_in_its_place_is_left_alone(
    project: _DefaultProject, operation: str
) -> None:
    _left_behind(project)
    project.git(project.main, "rebase", "--abort")
    if operation == "a merge":
        _merge(project)
    else:
        _rebase(project)
    before = project.state()

    recover_incomplete_integration(
        WorkspaceScope(project.run), config=project.config(), rebase_stop_resolver=_from_both
    )
    project.land(resolver=_from_both)

    assert project.state() == before


@pytest.mark.parametrize("operation", ["cherry-pick", "rebase", "running bisect"])
def test_the_cleanup_ladder_does_not_move_the_branch_underneath(
    project: _DefaultProject, operation: str
) -> None:
    project.commit(project.run, "work.txt", "landed\n")
    old = project.git(project.main, "rev-parse", "main")
    _OPERATIONS[operation][0](project)
    before = project.state()
    git = default_git_plumbing()

    assert git.land_in_worktree(project.run, project.run, "main", old) == "target-held"

    assert project.state() == before


def test_the_cleanup_ladder_leaves_the_branch_if_its_checkout_is_unknown(
    project: _DefaultProject,
) -> None:
    project.commit(project.run, "work.txt", "landed\n")
    old = project.git(project.main, "rev-parse", "main")
    _rebase(project)
    hidden = project.main / ".git" / "rebase-merge" / "head-name"
    hidden.chmod(0)
    try:
        git = default_git_plumbing()
        assert git.land_in_worktree(project.run, project.run, "main", old) == "target-held"
    finally:
        hidden.chmod(0o600)

    assert project.git(project.main, "rev-parse", "main") == old


def test_the_cleanup_ladder_updates_the_checkout_together_with_the_branch(
    project: _DefaultProject,
) -> None:
    tip = project.commit(project.run, "work.txt", "landed\n")
    old = project.git(project.main, "rev-parse", "main")
    (project.main / "notes.txt").write_text("mine\n", encoding="utf-8")

    git = default_git_plumbing()
    assert git.land_in_worktree(project.run, project.run, "main", old) == "landed"

    assert project.git(project.main, "rev-parse", "main") == tip
    assert (project.main / "work.txt").read_text(encoding="utf-8") == "landed\n"
    assert project.git(project.main, "status", "--porcelain") == "?? notes.txt"


def test_the_cleanup_ladder_leaves_a_checkout_with_edits_in_the_way(
    project: _DefaultProject,
) -> None:
    project.commit(project.run, "work.txt", "landed\n")
    old = project.git(project.main, "rev-parse", "main")
    (project.main / "work.txt").write_text("mine\n", encoding="utf-8")
    before = project.state()

    git = default_git_plumbing()
    assert git.land_in_worktree(project.run, project.run, "main", old) == "target-held"

    assert project.state() == before
    assert (project.main / "work.txt").read_text(encoding="utf-8") == "mine\n"


def test_the_cleanup_ladder_moves_a_branch_that_is_not_checked_out(
    project: _DefaultProject,
) -> None:
    tip = project.commit(project.run, "work.txt", "landed\n")
    old = project.git(project.main, "rev-parse", "main")
    project.git(project.main, "checkout", "-q", "side")

    git = default_git_plumbing()
    assert git.land_in_worktree(project.run, project.run, "main", old) == "landed"

    assert project.git(project.main, "rev-parse", "main") == tip


def test_the_cleanup_ladder_ends_a_stopped_apply_rebase_as_a_rebase(
    project: _DefaultProject,
) -> None:
    before = project.state()
    _apply_rebase(project)
    kind = read_in_progress_kind(project.main).value
    assert kind is InProgressKind.REBASE

    assert default_git_plumbing().abort_operation(project.main, kind)

    assert project.state() == before


@pytest.mark.parametrize("operation", ["rebase", "rebase --apply", "running bisect"])
def test_an_operation_that_cannot_be_read_is_left_alone(
    project: _DefaultProject, operation: str
) -> None:
    old = project.git(project.main, "rev-parse", "main")
    _OPERATIONS[operation][0](project)
    folder = project.main / ".git"
    names = ("rebase-merge/head-name", "rebase-apply/head-name", "BISECT_START")
    (hidden,) = [folder / name for name in names if (folder / name).exists()]
    project.commit(project.run, "work.txt", "landed\n")
    hidden.chmod(0)
    try:
        assert worktree_lookup(project.main, "main") == (WORKTREE_QUERY_FAILED, None)
        assert project.land().fast_forwarded
    finally:
        hidden.chmod(0o600)

    assert project.git(project.main, "rev-parse", "main") == old
    assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")


def test_an_unreadable_operation_on_the_checked_out_branch_is_left_alone(
    project: _DefaultProject, warnings: list[str]
) -> None:
    _am(project)
    before = project.state()
    folder = project.main / ".git" / "rebase-apply"
    project.commit(project.run, "work.txt", "landed\n")
    folder.chmod(0)
    try:
        assert project.land().fast_forwarded
    finally:
        folder.chmod(0o700)

    assert project.state() == before
    assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")
    (told,) = [line for line in warnings if str(project.main) in line]
    assert "an operation that could not be read is open there" in told


_DAMAGES: dict[str, Callable[[Path], object]] = {
    "missing": Path.unlink,
    "empty": lambda link: link.write_text("", encoding="utf-8"),
    "points nowhere": lambda link: link.write_text("gitdir: /not/there\n", encoding="utf-8"),
    "not readable": lambda link: link.chmod(0),
}


def _checkout_inside_another(project: _DefaultProject) -> Path:
    project.git(project.main, "checkout", "-qb", "outer")
    inside = project.main / "inside"
    project.git(project.main, "worktree", "add", "-q", str(inside), "main")
    return inside


@pytest.mark.parametrize("remote", [True, False])
@pytest.mark.parametrize("damage", list(_DAMAGES))
def test_a_checkout_without_a_usable_link_to_git_is_left_alone(
    project: _DefaultProject, warnings: list[str], damage: str, remote: bool
) -> None:
    inside = _checkout_inside_another(project)
    before = {name: project.git(project.main, "rev-parse", name) for name in ("main", "outer")}
    _DAMAGES[damage](inside / ".git")

    for number in range(3):
        project.commit(project.run, f"work{number}.txt", "landed\n")
        assert project.land(remote=remote).fast_forwarded is remote
    _ticks(project, 2)

    after = {name: project.git(project.main, "rev-parse", name) for name in ("main", "outer")}
    assert after == before
    assert not (project.main / "work0.txt").exists()
    if remote:
        assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")
    (told,) = [line for line in warnings if str(inside) in line and "CRITICAL" not in line]
    repair = "`git worktree repair`"
    assert (repair in told) is (damage != "not readable")
    assert ("readable" in told) is (damage == "not readable")


@pytest.mark.parametrize("damage", ["missing", "empty", "points nowhere"])
def test_the_named_repair_lets_the_landing_go_on(project: _DefaultProject, damage: str) -> None:
    inside = _checkout_inside_another(project)
    _DAMAGES[damage](inside / ".git")
    tip = project.commit(project.run, "work.txt", "landed\n")
    assert not project.land(remote=False).fast_forwarded

    project.git(project.run, "worktree", "repair")

    assert project.land(remote=False).fast_forwarded
    assert project.git(inside, "rev-parse", "HEAD") == tip
    assert (inside / "work.txt").exists()


def test_a_deleted_worktree_does_not_hold_the_branch(project: _DefaultProject) -> None:
    gone = project.base / "gone"
    project.git(project.main, "worktree", "add", "-q", "--detach", str(gone))
    project.git(project.main, "checkout", "-q", "side")
    gone.rename(project.base / "moved")

    assert worktree_lookup(project.main, "main") == (WORKTREE_NOT_CHECKED_OUT, None)


@pytest.mark.parametrize("with_resolver", [True, False])
def test_a_rebase_that_the_person_starts_meanwhile_is_neither_solved_nor_ended(
    project: _DefaultProject, monkeypatch: pytest.MonkeyPatch, with_resolver: bool
) -> None:
    project.commit(project.main, "own.txt", "own\n")
    project.someone_pushes("theirs.txt")
    project.commit(project.run, "work.txt", "landed\n")
    states: list[dict[str, str]] = []
    real = auto_integrate_remote_reconcile.rebase_onto

    def _late(upstream: str, *, repo_root: Path) -> RebaseResult:
        if not states:
            _rebase(project)
            states.append(project.state())
        return real(upstream, repo_root=repo_root)

    monkeypatch.setattr(auto_integrate_remote_reconcile, "rebase_onto", _late)

    landed = project.land(resolver=_from_both if with_resolver else None)

    assert states == [project.state()]
    assert landed.fast_forwarded
    assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")
    assert read_record(project.run) is None


@pytest.mark.parametrize("breaks", [False, True])
def test_a_rebase_of_unknown_origin_is_kept_until_git_says_whose_it_is(
    project: _DefaultProject, monkeypatch: pytest.MonkeyPatch, breaks: bool
) -> None:
    project.commit(project.main, "both.txt", "own\n")
    project.someone_pushes("both.txt")
    project.commit(project.run, "work.txt", "landed\n")

    def _no_answer(_root: Path) -> tuple[None, None]:
        if breaks:
            raise OSError("git state cannot be read")
        return None, None

    with monkeypatch.context() as silent:
        silent.setattr(auto_integrate_remote_reconcile, "current_rebase_identity", _no_answer)
        project.land(resolver=_from_both)

    assert (project.main / ".git" / "rebase-merge").exists()
    record = read_record(project.run)
    assert record is not None
    assert record.operation_kind == "target_reconcile"

    project.land(resolver=_from_both)
    assert project.land(resolver=_from_both).fast_forwarded

    assert not (project.main / ".git" / "rebase-merge").exists()
    assert project.git(project.origin, "show", "main:both.txt") == "from both"
    assert project.on_origin() == project.git(project.run, "rev-parse", "HEAD")


def test_a_rebase_whose_owner_cannot_be_read_gives_a_reason(
    project: _DefaultProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.commit(project.main, "both.txt", "own\n")
    project.someone_pushes("both.txt")
    project.git(project.main, "fetch", "-q")

    def _no_answer(_root: Path) -> tuple[str, str]:
        raise OSError("git state cannot be read")

    monkeypatch.setattr(auto_integrate_remote_reconcile, "current_rebase_identity", _no_answer)

    outcome = auto_integrate_remote_reconcile.reconcile_target_onto_remote(
        project.run, "main", "origin"
    )

    assert not outcome.reconciled
    assert f"did not say whose rebase is open in {project.main}" in outcome.reason
    assert (project.main / ".git" / "rebase-merge").exists()
    assert read_record(project.run) is not None


def test_a_foreign_rebase_that_has_just_ended_still_gives_a_reason(
    project: _DefaultProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.commit(project.main, "both.txt", "own\n")
    project.someone_pushes("both.txt")
    project.git(project.main, "fetch", "-q")

    def _ends_now(root: Path) -> tuple[str, str]:
        project.git(root, "rebase", "--abort")
        return "a" * 40, "b" * 40

    monkeypatch.setattr(auto_integrate_remote_reconcile, "current_rebase_identity", _ends_now)

    outcome = auto_integrate_remote_reconcile.reconcile_target_onto_remote(
        project.run, "main", "origin"
    )

    assert not outcome.reconciled
    assert "will retry" in outcome.reason


@pytest.mark.parametrize("name", ["ralph-reconcile-main-notes", "ralph-reconcile-main-a1b2c3d4"])
def test_a_folder_of_the_person_is_never_taken_for_a_temporary_checkout(
    project: _DefaultProject, name: str
) -> None:
    project.git(project.main, "checkout", "-q", "side")
    theirs = project.base / name
    project.git(project.main, "worktree", "add", "-q", str(theirs), "main")
    project.commit(theirs, "both.txt", "own\n")
    (theirs / "draft.txt").write_text("not committed\n", encoding="utf-8")
    project.someone_pushes("both.txt")
    project.git(project.main, "fetch", "-q")
    project.git(theirs, "rebase", "-q", "origin/main", check=False)
    stopped_at = project.git(theirs, "rev-parse", "HEAD")

    auto_integrate_remote_reconcile.reconcile_target_onto_remote(project.run, "main", "origin")

    assert (theirs / "draft.txt").read_text(encoding="utf-8") == "not committed\n"
    assert project.git(theirs, "rev-parse", "HEAD") == stopped_at
    assert "rebase in progress" in project.git(theirs, "status")


@pytest.mark.parametrize("remote", [True, False])
@pytest.mark.parametrize("state", ["clean", "stopped rebase", "gone"])
def test_an_unmarked_leftover_does_not_hold_up_landings_for_good(
    project: _DefaultProject, warnings: list[str], state: str, remote: bool
) -> None:
    project.commit(project.main, "both.txt", "own\n")
    project.git(project.main, "checkout", "-q", "side")
    left = project.base / "ralph-reconcile-main-a1b2c3d4"
    project.git(project.main, "worktree", "add", "-q", str(left), "main")
    if state == "stopped rebase":
        project.git(project.main, "branch", "upstream", "main~1")
        upstream = project.base / "upstream"
        project.git(project.main, "worktree", "add", "-q", str(upstream), "upstream")
        project.commit(upstream, "both.txt", "theirs\n")
        project.git(left, "rebase", "-q", "upstream", check=False)
        assert "rebase in progress" in project.git(left, "status")
    elif state == "gone":
        shutil.rmtree(left)
    ways_out = {
        "stopped rebase": ("rebase", "--abort"),
        "gone": ("worktree", "remove"),
    }
    held = state in ways_out

    for number in range(3):
        project.commit(project.run, f"work{number}.txt", "landed\n")
        assert project.land(remote=remote).fast_forwarded is (remote or not held)
    tip = project.git(project.run, "rev-parse", "HEAD")

    if remote:
        assert project.on_origin() == tip
    told = [line for line in warnings if str(left) in line and "CRITICAL" not in line]
    assert len(told) == held
    if not held:
        assert project.git(project.main, "rev-parse", "main") == tip
        return
    way_out = ways_out[state]
    assert f"`git {' '.join(way_out)}`" in told[0]
    if state == "gone":
        project.git(project.run, *way_out, str(left))
    else:
        project.git(left, *way_out)
    assert project.land(remote=remote).fast_forwarded
    assert project.git(project.main, "rev-parse", "main") == project.git(
        project.run, "rev-parse", "HEAD"
    )


def test_a_temporary_checkout_that_ralph_left_behind_is_removed(
    project: _DefaultProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.commit(project.main, "own.txt", "own\n")
    project.git(project.main, "checkout", "-q", "side")
    project.someone_pushes("theirs.txt")
    project.git(project.main, "fetch", "-q")
    project.git(project.main, "update-ref", "refs/heads/origin/main", "refs/remotes/origin/main")
    monkeypatch.setattr(tempfile, "tempdir", str(project.base))
    real = auto_integrate_remote_reconcile.run_git

    def _killed(_upstream: str, *, repo_root: Path) -> RebaseResult:
        raise RuntimeError(f"killed in {repo_root}")

    def _keeps_the_checkout(
        args: Sequence[str], *, cwd: Path | None = None, label: str = ""
    ) -> GitRunResult:
        shown = ("worktree", "list") if tuple(args[:2]) == ("worktree", "remove") else args
        return real(shown, cwd=cwd, label=label)

    with monkeypatch.context() as crash:
        crash.setattr(auto_integrate_remote_reconcile, "rebase_onto", _killed)
        crash.setattr(auto_integrate_remote_reconcile, "run_git", _keeps_the_checkout)
        crash.setattr(shutil, "rmtree", lambda *_args, **_kwargs: None)
        auto_integrate_remote_reconcile.reconcile_target_onto_remote(project.run, "main", "origin")
    (left,) = project.base.glob("ralph-reconcile-*")
    assert str(left) in project.git(project.main, "worktree", "list")

    outcome = auto_integrate_remote_reconcile.reconcile_target_onto_remote(
        project.run, "main", "origin"
    )

    assert outcome.reconciled
    assert not left.exists()
    assert "ralph-reconcile-" not in project.git(project.main, "worktree", "list")
    names = project.git(project.main, "ls-tree", "--name-only", "main").split()
    assert {"own.txt", "theirs.txt"} <= set(names)


def test_a_rebase_of_ralph_is_recognised_after_origin_moved_on(project: _DefaultProject) -> None:
    project.commit(project.main, "both.txt", "own\n")
    project.someone_pushes("both.txt")
    project.commit(project.run, "work.txt", "landed\n")

    def _solve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        project.someone_pushes("late.txt")
        project.git(project.main, "fetch", "-q")
        return _from_both(root, _target, _stop)

    assert project.land(resolver=_solve).fast_forwarded

    assert not (project.main / ".git" / "rebase-merge").exists()
    assert project.git(project.origin, "show", "main:both.txt") == "from both"


def test_a_target_that_git_cannot_locate_is_reconciled_later(
    project: _DefaultProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.commit(project.main, "own.txt", "own\n")
    project.someone_pushes("theirs.txt")
    project.git(project.main, "fetch", "-q")
    before = project.state()
    monkeypatch.setattr(
        auto_integrate_remote_reconcile,
        "worktree_lookup",
        lambda _root, _branch: (WORKTREE_QUERY_FAILED, None),
    )

    outcome = auto_integrate_remote_reconcile.reconcile_target_onto_remote(
        project.run, "main", "origin"
    )

    assert not outcome.reconciled
    assert "git did not say where" in outcome.reason
    assert project.state() == before


def test_a_git_that_does_not_answer_in_time_means_hands_off(
    project: _DefaultProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _slow(*_args: object, **_kwargs: object) -> tuple[str, Path | None]:
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr("ralph.pipeline._auto_integrate_reclaim.worktree_lookup", _slow)

    found = auto_integrate_ff.target_worktree_lookup(project.run, "main")

    assert found == (WORKTREE_QUERY_FAILED, None)


def test_an_operation_state_that_takes_too_long_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _slow(*_args: object, **_kwargs: object) -> GitRunResult:
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(git_command_queue, "route_run_git", _slow)

    assert read_in_progress_kind(tmp_path).is_unknown


@pytest.mark.parametrize("operation", ["settled cherry-pick", "rebase", "running bisect"])
def test_the_background_update_waits_until_the_operation_has_ended(
    project: _DefaultProject, operation: str
) -> None:
    ends = {
        "settled cherry-pick": ("cherry-pick", "--abort"),
        "rebase": ("rebase", "--abort"),
        "running bisect": ("bisect", "reset"),
    }
    theirs = project.someone_pushes("theirs.txt")
    _OPERATIONS[operation][0](project)
    before = project.state()

    _ticks(project, 3)
    assert project.state() == before

    project.git(project.main, *ends[operation])
    _ticks(project, 1)
    assert project.git(project.main, "rev-parse", "main") == theirs


@pytest.mark.parametrize("operation", ["bisect", "cherry-pick"])
def test_the_background_update_leaves_an_operation_in_the_folder_of_the_run(
    project: _DefaultProject, operation: str
) -> None:
    starts = {
        "bisect": ("bisect", "start"),
        "cherry-pick": ("update-ref", "--no-deref", "CHERRY_PICK_HEAD", "main"),
    }
    ends = {"bisect": ("bisect", "reset"), "cherry-pick": ("cherry-pick", "--quit")}
    theirs = project.someone_pushes("theirs.txt")
    old = project.git(project.run, "rev-parse", "HEAD")
    project.git(project.run, *starts[operation])

    _ticks(project, 3)
    assert project.git(project.main, "rev-parse", "main") == theirs
    assert project.git(project.run, "rev-parse", "HEAD") == old

    project.git(project.run, *ends[operation])
    _ticks(project, 2)
    assert project.git(project.run, "rev-parse", "HEAD") == theirs


def test_a_landing_without_a_remote_goes_on_when_the_operation_ends_in_time(
    project: _DefaultProject,
) -> None:
    _merge(project)
    tip = project.commit(project.run, "work.txt", "landed\n")
    waits: list[float] = []

    def _ended_meanwhile(seconds: float) -> None:
        if not waits:
            project.git(project.main, "merge", "--abort")
        waits.append(seconds)

    landed = auto_integrate_after_commit(
        project.config(remote=False),
        WorkspaceScope(project.run),
        RebaseState(),
        sleep=_ended_meanwhile,
        jitter=lambda: 0.0,
    )

    assert landed is not None
    assert landed.fast_forwarded
    assert len(waits) == 1
    assert project.git(project.main, "rev-parse", "main") == tip


def _crash_before_the_rebase(project: _DefaultProject, monkeypatch: pytest.MonkeyPatch) -> str:
    project.commit(project.main, "own.txt", "own\n")
    theirs = project.someone_pushes("theirs.txt")
    project.commit(project.run, "work.txt", "landed\n")

    def _killed(_upstream: str, *, repo_root: Path) -> RebaseResult:
        raise KeyboardInterrupt

    with monkeypatch.context() as crash:
        crash.setattr(auto_integrate_remote_reconcile, "rebase_onto", _killed)
        with pytest.raises(KeyboardInterrupt):
            project.land()
    record = read_record(project.run)
    assert record is not None
    assert record.pre_target_sha == theirs
    return theirs


def test_an_operation_started_after_such_a_crash_is_left_alone(
    project: _DefaultProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    _crash_before_the_rebase(project, monkeypatch)
    _settled_cherry_pick(project)
    before = project.state()

    recover_incomplete_integration(WorkspaceScope(project.run), config=project.config())

    assert project.state() == before


def test_a_crash_before_the_rebase_started_is_finished_by_the_next_start(
    project: _DefaultProject, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs = _crash_before_the_rebase(project, monkeypatch)

    recovered = recover_incomplete_integration(WorkspaceScope(project.run), config=project.config())

    assert recovered is not None
    assert recovered.fast_forwarded
    project.git(project.main, "merge-base", "--is-ancestor", theirs, "main")
    assert all((project.main / name).exists() for name in ("own.txt", "work.txt"))
    assert project.on_origin() == project.git(project.main, "rev-parse", "main")
    assert read_record(project.run) is None
