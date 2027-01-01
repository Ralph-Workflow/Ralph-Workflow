from __future__ import annotations

import json
import shutil
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from ralph.agents.completion_signals import (
    completion_signals_terminal,
    counting_refused_declaration,
    evaluate_completion,
)
from ralph.git.commit_record import CommitRecord
from ralph.mcp.artifacts.resolver_summaries import (
    ACCEPTED,
    POSTPONED,
    REFUSED,
    keep_resolver_summary,
    resolver_summaries,
)
from ralph.mcp.protocol.env import DEV_DEADLINE_EPOCH_ENV, DEV_WARN_EPOCH_ENV
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.coordination import handle_declare_complete
from ralph.mcp.tools.running_subagents import running_subagents_scope
from ralph.pipeline import resolved_conflicts
from ralph.pipeline.conflict_resolution import driver as driver_module
from ralph.pipeline.conflict_resolution.pipeline_entrypoints import (
    run_rebase_conflict_resolution_pipeline,
)
from ralph.pipeline.conflict_resolution.rebase_loop import (
    RebaseStop,
    finish_resolved_rebase_stops,
    resolve_rebase_in_progress,
)
from ralph.pipeline.resolved_conflicts import (
    ResolvedConflict,
    commit_records,
    conflicts_of_the_run_in,
    finish_open_conflict,
    forget_judged_conflicts,
    hand_over_conflicts_to_their_runs,
    hand_over_resolved_conflict,
    open_conflict,
    remember_resolved_conflict,
    resolved_conflicts_for_analysis,
    resolved_conflicts_for_planning,
)
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests.test_a_conflict_resolution_is_judged_by_the_next_analysis import (
    claim,
    run_branch,
)
from tests.test_a_declared_deletion_resolves_a_conflict import _session
from tests.test_conflict_resolution_pipeline import (
    _config,
    _policy_bundle,
    _probe_reachable_deps,
)
from tests.test_pending_merge_commit_recovery import _git

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.pipeline.resolution_outcome import StopResolutionOutcome

_RECORD = ".agent/resolved_conflicts.json"
_CLAIM = "Dropped main's change."
_NOT_SEEN = "did not see the resolver finish this conflict"
_REFUSED = "its completion was refused, so this may describe work that was not finished"


class _RalphStopped(BaseException):
    pass


def _declare(
    root: Path, summary: str, *running: str, needs: str | None = None, drain: str | None = None
) -> bool:
    session = AgentSession(
        session_id="resolver-1",
        run_id="run-1",
        drain=drain or "rebase_conflict_resolution",
        capabilities={"artifact.submit"},
        required_artifact_type=needs,
    )
    with running_subagents_scope(running):
        result = handle_declare_complete(session, FsWorkspace(root), {"summary": summary})
    return not result.is_error


def _conflict(number: int = 1, *paths: str) -> ResolvedConflict:
    return ResolvedConflict(
        target="main",
        ours=f"{number:040x}",
        theirs="b2",
        replayed=f"{number}\0run@example.com\0fix",
        paths=paths or ("a.py",),
        target_commits=(),
    )


def _git_cannot_answer(*_args: object, **_options: object) -> None:
    raise OSError("git does not answer")


@pytest.fixture
def no_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resolved_conflicts, "run_git", _git_cannot_answer)


@pytest.fixture
def no_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DEV_WARN_EPOCH_ENV, raising=False)
    monkeypatch.delenv(DEV_DEADLINE_EPOCH_ENV, raising=False)


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
@pytest.mark.parametrize("declared", [True, False])
def test_a_conflict_that_the_next_start_finishes_is_reported(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    ours = run_branch(tmp_git_repo)
    theirs = _git(tmp_git_repo, "rev-parse", "landed").stdout.strip()
    _git(tmp_git_repo, "rebase", "landed")
    monkeypatch.setattr(driver_module, "resolution_chain_agents", lambda _b: ("claude",))

    def _resolver(where: Path, target: str, stop: RebaseStop) -> StopResolutionOutcome:
        def _agent(_name: str, _prompt: Path, _round: int) -> bool:
            (where / "a.py").write_text("only ours\n", encoding="utf-8")
            if declared:
                _declare(where, _CLAIM)
            raise _RalphStopped

        return run_rebase_conflict_resolution_pipeline(
            root=where,
            target=target,
            stop=stop,
            config=_config(),
            pipeline_deps=_probe_reachable_deps(_policy_bundle()),
            workspace_scope=WorkspaceScope(where),
            policy_bundle=_policy_bundle(),
            display=None,
            display_context=None,
            invoke=_agent,
            session=_session(),
        )

    with pytest.raises(_RalphStopped):
        resolve_rebase_in_progress(tmp_git_repo, "landed", _resolver)
    assert resolved_conflicts_for_analysis(tmp_git_repo, "") == ""

    assert finish_resolved_rebase_stops(tmp_git_repo, "landed")

    notice = resolved_conflicts_for_analysis(tmp_git_repo, "")
    landed = _git(tmp_git_repo, "rev-parse", "HEAD").stdout.strip()
    assert f"Commit `{landed}`, this run's commit `{ours}` replayed" in notice
    assert _NOT_SEEN in notice
    assert "or a later rebase went through without a conflict" in notice
    assert "in conflict: `a.py`" in notice
    assert f"  - `{theirs[:7]}" in notice
    assert (f"  > {_CLAIM}" in notice) is declared
    assert ("The resolver left no summary." in notice) is not declared


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_conflict_finished_in_the_checkout_of_main_reaches_the_run(
    tmp_git_repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    run_folder = tmp_path_factory.mktemp("run") / "wt"
    _git(tmp_git_repo, "worktree", "add", "-q", "--detach", str(run_folder))
    ours = run_branch(tmp_git_repo)
    _git(tmp_git_repo, "rebase", "landed")
    with conflicts_of_the_run_in(run_folder):
        open_conflict(tmp_git_repo, replace(_conflict(), ours=ours))
    (tmp_git_repo / "a.py").write_text("only ours\n", encoding="utf-8")
    keep_resolver_summary(tmp_git_repo, claim(_CLAIM))

    assert finish_resolved_rebase_stops(tmp_git_repo, "landed")

    assert json.loads((tmp_git_repo / _RECORD).read_text(encoding="utf-8")) == []
    (kept,) = json.loads((run_folder / _RECORD).read_text(encoding="utf-8"))
    assert (kept["ours"], kept["run_folder"]) == (ours, "")
    assert _CLAIM in json.dumps(kept["summaries"])


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_conflict_stays_where_it_is_when_its_run_is_in_no_folder_of_this_project(
    tmp_git_repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    other = tmp_path_factory.mktemp("other")
    _git(other, "init", "-q")
    for number, folder in enumerate((other, other / "gone"), start=1):
        with conflicts_of_the_run_in(folder):
            open_conflict(tmp_git_repo, _conflict(number))
    open_conflict(tmp_git_repo, _conflict(3))

    hand_over_conflicts_to_their_runs(tmp_git_repo)

    kept = json.loads((tmp_git_repo / _RECORD).read_text(encoding="utf-8"))
    assert [item["run_folder"] for item in kept] == [str(other), str(other / "gone"), ""]
    assert not (other / ".agent").exists()


def _checkouts(top: Path, *names: str) -> list[Path]:
    main = top / "main"
    (main / ".git").mkdir(parents=True)
    for name in names:
        entry = main / ".git" / "worktrees" / name
        entry.mkdir(parents=True)
        (entry / "commondir").write_text("../..\n", encoding="utf-8")
        (top / name).mkdir()
        (top / name / ".git").write_text(f"gitdir: {entry}\n", encoding="utf-8")
    return [main, *(top / name for name in names)]


@pytest.mark.usefixtures("no_git")
def test_work_that_was_put_back_goes_only_to_the_run_it_belongs_to(tmp_path: Path) -> None:
    main, one, two = _checkouts(tmp_path, "one", "two")
    put_back = replace(_conflict(), ours="", replayed="")
    for folder in (one, two):
        with conflicts_of_the_run_in(folder):
            remember_resolved_conflict(main, put_back, [claim(f"from {folder.name}")])
    remember_resolved_conflict(main, put_back, [claim("from main")])

    hand_over_conflicts_to_their_runs(main)

    assert "> from main" in resolved_conflicts_for_analysis(main, "")
    assert "> from one" in resolved_conflicts_for_analysis(one, "")
    assert "> from two" in resolved_conflicts_for_analysis(two, "")
    assert "from two" not in resolved_conflicts_for_analysis(one, "")


@pytest.mark.usefixtures("no_git")
def test_a_conflict_that_cannot_be_written_to_its_run_stays_where_it_is(tmp_path: Path) -> None:
    main, run = _checkouts(tmp_path, "run")
    (run / ".agent").write_text("in the way", encoding="utf-8")
    remember_resolved_conflict(main, _conflict(), [claim(_CLAIM)])

    hand_over_resolved_conflict(main, run, _conflict().ours)

    assert f"  > {_CLAIM}" in resolved_conflicts_for_analysis(main, "")


@pytest.mark.usefixtures("no_git")
def test_the_folder_of_a_run_that_is_gone_is_not_made_again(tmp_path: Path) -> None:
    main, checkout = _checkouts(tmp_path, "checkout")
    gone = main / "worktrees" / "gone"
    with conflicts_of_the_run_in(gone):
        remember_resolved_conflict(checkout, _conflict(), [claim(_CLAIM)])

    hand_over_conflicts_to_their_runs(checkout)

    assert not gone.exists()
    assert f"  > {_CLAIM}" in resolved_conflicts_for_analysis(checkout, "")


@pytest.mark.usefixtures("no_git")
def test_a_conflict_does_not_go_to_the_module_next_door(tmp_path: Path) -> None:
    folders = []
    for name in ("a", "b"):
        gitdir = tmp_path / "super" / ".git" / "modules" / name
        gitdir.mkdir(parents=True)
        folder = tmp_path / "super" / name
        folder.mkdir()
        (folder / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        folders.append(folder)
    here, next_door = folders
    with conflicts_of_the_run_in(next_door):
        remember_resolved_conflict(here, _conflict(), [claim(_CLAIM)])

    hand_over_conflicts_to_their_runs(here)

    assert f"  > {_CLAIM}" in resolved_conflicts_for_analysis(here, "")
    assert not (next_door / ".agent").exists()


def test_a_merge_finished_later_is_not_explained_by_a_rebase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_conflict(tmp_path, replace(_conflict(), replayed=""))
    merge = CommitRecord("c3", (_conflict().ours, _conflict().theirs), "")
    monkeypatch.setattr(resolved_conflicts, "commit_records", lambda *_args: [merge])

    notice = resolved_conflicts_for_analysis(tmp_path, "")

    assert "Merge commit `c3`" in notice
    assert _NOT_SEEN in notice
    assert "later rebase" not in notice


@pytest.mark.usefixtures("no_git")
def test_a_record_written_before_an_update_is_still_read(tmp_path: Path) -> None:
    remember_resolved_conflict(tmp_path, _conflict(), [claim(_CLAIM)])
    record = tmp_path / _RECORD
    (kept,) = json.loads(record.read_text(encoding="utf-8"))
    del kept["run_folder"]
    record.write_text(json.dumps([kept]), encoding="utf-8")

    assert f"  > {_CLAIM}" in resolved_conflicts_for_analysis(tmp_path, "")


@pytest.mark.usefixtures("no_git")
def test_a_conflict_that_was_opened_but_never_landed_is_not_reported(tmp_path: Path) -> None:
    open_conflict(tmp_path, _conflict())

    assert resolved_conflicts_for_analysis(tmp_path, "") == ""


@pytest.mark.usefixtures("no_git")
def test_rounds_before_a_restart_keep_their_claims_and_files(tmp_path: Path) -> None:
    open_conflict(tmp_path, _conflict(1, "a.py", "b.py"))
    keep_resolver_summary(tmp_path, claim("a.py: kept ours"))

    open_conflict(tmp_path, _conflict(1, "b.py"))
    keep_resolver_summary(tmp_path, claim("b.py: kept both"))
    finish_open_conflict(tmp_path, _conflict(1, "b.py"))
    assert resolver_summaries(tmp_path) == ()

    notice = resolved_conflicts_for_analysis(tmp_path, "")
    assert notice.index("  > a.py: kept ours") < notice.index("  > b.py: kept both")
    assert "in conflict: `a.py`, `b.py`" in notice
    assert notice.count("The two sides:") == 1
    assert _NOT_SEEN not in notice


@pytest.mark.usefixtures("no_git")
def test_a_waiting_summary_belongs_to_the_conflict_it_was_written_for(tmp_path: Path) -> None:
    open_conflict(tmp_path, _conflict(1))
    keep_resolver_summary(tmp_path, claim("of the first"))
    open_conflict(tmp_path, _conflict(2))
    finish_open_conflict(tmp_path, _conflict(2))

    assert "of the first" not in resolved_conflicts_for_analysis(tmp_path, "")


@pytest.mark.usefixtures("no_git")
def test_a_conflict_without_a_known_commit_is_reported_once(tmp_path: Path) -> None:
    unnamed = ResolvedConflict("main", "", "", "", ("a.py",), ())
    open_conflict(tmp_path, unnamed)
    keep_resolver_summary(tmp_path, claim("kept ours"))
    finish_open_conflict(tmp_path, unnamed)
    remember_resolved_conflict(tmp_path, unnamed, [claim("another one")])

    notice = resolved_conflicts_for_analysis(tmp_path, "")
    assert notice.count("No commit is known for this one") == 2
    assert notice.index("  > kept ours") < notice.index("  > another one")


@pytest.mark.usefixtures("no_git")
@pytest.mark.parametrize(("finished", "kept"), [("a.py", True), ("z.py", False)])
def test_a_claim_without_a_known_commit_stays_with_its_files(
    tmp_path: Path, finished: str, kept: bool
) -> None:
    open_conflict(tmp_path, ResolvedConflict("main", "", "", "", ("a.py",), ()))
    keep_resolver_summary(tmp_path, claim(_CLAIM))
    assert resolved_conflicts_for_planning(tmp_path, "") == ""

    finish_open_conflict(tmp_path, ResolvedConflict("main", "", "", "", (finished,), ()))

    assert (f"  > {_CLAIM}" in resolved_conflicts_for_analysis(tmp_path, "")) is kept


@pytest.mark.usefixtures("no_git")
def test_conflicts_that_did_not_fit_are_shown_by_the_next_prompt(tmp_path: Path) -> None:
    for number in range(1, 13):
        remember_resolved_conflict(tmp_path, _conflict(number), [claim(f"claim {number}.")])

    first = resolved_conflicts_for_analysis(tmp_path, "")
    forget_judged_conflicts(tmp_path, accepted=True)
    second = resolved_conflicts_for_planning(tmp_path, "")
    forget_judged_conflicts(tmp_path, accepted=True)

    assert [n for n in range(1, 13) if f"> claim {n}." in first] == list(range(1, 11))
    assert "2 more are not shown here" in first
    assert "`.agent/resolved_conflicts.json`" in first
    assert [n for n in range(1, 13) if f"> claim {n}." in second] == [11, 12]
    assert "not shown here" not in second


@pytest.mark.usefixtures("no_git")
def test_every_conflict_is_shown_although_no_analysis_accepts(tmp_path: Path) -> None:
    for number in range(1, 13):
        remember_resolved_conflict(tmp_path, _conflict(number), [claim(f"claim {number}.")])

    shown = resolved_conflicts_for_analysis(tmp_path, "")
    forget_judged_conflicts(tmp_path, accepted=False)
    shown += resolved_conflicts_for_analysis(tmp_path, "")

    assert all(f"> claim {number}." in shown for number in range(1, 13))


@pytest.mark.usefixtures("no_git")
def test_a_full_record_gives_up_an_unfinished_conflict_first(tmp_path: Path) -> None:
    remember_resolved_conflict(tmp_path, _conflict(1), [claim("the oldest")])
    open_conflict(tmp_path, _conflict(2))
    record = tmp_path / ".agent" / "resolved_conflicts.json"
    [oldest, unfinished] = json.loads(record.read_text(encoding="utf-8"))
    record.write_text(json.dumps([oldest, *[unfinished] * 199]), encoding="utf-8")

    remember_resolved_conflict(tmp_path, _conflict(3), [claim("the newest")])

    notice = resolved_conflicts_for_analysis(tmp_path, "")
    assert "> the oldest" in notice
    assert "> the newest" in notice


@pytest.mark.usefixtures("no_git")
def test_the_record_outlives_the_temporary_files_of_a_run(tmp_path: Path) -> None:
    (tmp_path / ".agent" / "tmp").mkdir(parents=True)
    open_conflict(tmp_path, _conflict())
    keep_resolver_summary(tmp_path, claim(_CLAIM))

    shutil.rmtree(tmp_path / ".agent" / "tmp")
    finish_open_conflict(tmp_path, _conflict())

    assert f"  > {_CLAIM}" in resolved_conflicts_for_analysis(tmp_path, "")


@pytest.mark.usefixtures("no_git")
def test_a_second_resolution_of_a_conflict_keeps_the_first_claim(tmp_path: Path) -> None:
    remember_resolved_conflict(tmp_path, _conflict(), [claim(_CLAIM)])
    remember_resolved_conflict(tmp_path, _conflict(), [])

    assert f"  > {_CLAIM}" in resolved_conflicts_for_analysis(tmp_path, "")


@pytest.mark.usefixtures("no_git")
def test_an_unfinished_conflict_moves_with_its_waiting_summary(tmp_path: Path) -> None:
    there, here = tmp_path / "there", tmp_path / "here"
    open_conflict(there, _conflict())
    keep_resolver_summary(there, claim(_CLAIM))

    hand_over_resolved_conflict(there, here, _conflict().ours)
    finish_open_conflict(here, _conflict())

    assert f"  > {_CLAIM}" in resolved_conflicts_for_analysis(here, "")


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_commits_that_look_alike_are_told_apart_by_the_files_in_conflict(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_AUTHOR_DATE", "1700000000 +0000")
    shas = []
    for name, text in (("a.py", "landed\n"), ("a.py", "ours\n"), ("b.py", "ours\n")):
        (tmp_git_repo / name).write_text(text, encoding="utf-8")
        _git(tmp_git_repo, "add", name)
        _git(tmp_git_repo, "commit", "-qm", "fix")
        shas.append(_git(tmp_git_repo, "rev-parse", "HEAD").stdout.strip())
    landed, in_a, in_b = shas
    [record] = commit_records(tmp_git_repo, "-1", in_a)

    def _named(*paths: str) -> str:
        conflict = ResolvedConflict("main", "c" * 40, landed, record.identity, paths, ())
        remember_resolved_conflict(tmp_git_repo, conflict, [])
        notice = resolved_conflicts_for_analysis(tmp_git_repo, "")
        forget_judged_conflicts(tmp_git_repo, accepted=True)
        return notice

    assert f"- Commit `{in_a}`, this run's commit" in _named("a.py")
    assert f"- Commit `{in_b}`, this run's commit" in _named("b.py")
    assert f"- One of the commits `{in_b}`, `{in_a}` is this run's" in _named("a.py", "b.py")


@pytest.mark.usefixtures("no_time_limit", "no_git")
@pytest.mark.parametrize(
    ("running", "needs", "outcome", "words"),
    [
        (("part 1",), None, POSTPONED, "postponed because its subagents were still running"),
        ((), "development_result", REFUSED, _REFUSED),
    ],
)
def test_a_resolver_that_ends_after_a_declaration_that_did_not_pass_leaves_its_summary(
    tmp_path: Path, running: tuple[str, ...], needs: str | None, outcome: str, words: str
) -> None:
    open_conflict(tmp_path, _conflict())
    assert not _declare(tmp_path, _CLAIM, *running, needs=needs)

    ended = counting_refused_declaration(evaluate_completion)(tmp_path, run_id="run-1")

    assert completion_signals_terminal(ended)
    assert resolver_summaries(tmp_path) == (claim(_CLAIM, outcome),)
    finish_open_conflict(tmp_path, _conflict())
    notice = resolved_conflicts_for_analysis(tmp_path, "")
    assert notice.index(words) < notice.index(f"  > {_CLAIM}")
    assert "its completion was accepted" not in notice


@pytest.mark.usefixtures("no_time_limit", "no_git")
def test_each_declaration_is_shown_in_order_with_what_became_of_it(tmp_path: Path) -> None:
    open_conflict(tmp_path, _conflict())
    assert not _declare(tmp_path, "a.py is half done", needs="development_result")
    assert not _declare(tmp_path, _CLAIM, "part 1")
    assert _declare(tmp_path, "All done.")
    finish_open_conflict(tmp_path, _conflict())

    notice = resolved_conflicts_for_analysis(tmp_path, "")

    told = [_REFUSED, "> a.py is half done", "postponed", f"> {_CLAIM}", "was accepted):"]
    places = [notice.index(text) for text in (*told, "> All done.")]
    assert places == sorted(places)


@pytest.mark.usefixtures("no_time_limit")
def test_the_same_text_is_kept_once_with_its_last_outcome(tmp_path: Path) -> None:
    assert not _declare(tmp_path, _CLAIM, "part 1")
    assert not _declare(tmp_path, "b.py is half done", needs="development_result")
    assert _declare(tmp_path, _CLAIM, "part 1")
    assert _declare(tmp_path, _CLAIM)

    assert resolver_summaries(tmp_path) == (
        claim("b.py is half done", REFUSED),
        claim(_CLAIM, ACCEPTED),
    )
