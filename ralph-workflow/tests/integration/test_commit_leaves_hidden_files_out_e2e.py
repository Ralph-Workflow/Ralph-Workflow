from __future__ import annotations

import contextlib
import os
import shutil
import signal
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import click
import pytest
from git import Actor, Repo
from loguru import logger

from ralph.agents.invoke.agent_temp_dir import sweep_abandoned_private_tmpdirs
from ralph.cli.commands import commit as commit_command
from ralph.config.bootstrap import auto_seed_default_git_exclude
from ralph.config.models import UnifiedConfig
from ralph.git.operations import has_uncommitted_changes, list_changed_paths, stage_all
from ralph.git.proposal_seal import diff_tree, seal_pending
from ralph.git.run_start_files import finish_run_baseline, start_run_baseline
from ralph.mcp.tools.git_read import GIT_STATUS_READ_CAPABILITY, handle_git_status
from ralph.phases.commit_review import TripwireThresholds, evaluate_tripwires
from ralph.pipeline.commit_executor import execute_commit_effect
from ralph.pipeline.effect_router import is_empty_commit_phase
from ralph.pipeline.effects import CommitEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.rebase_state import RebaseState
from ralph.pipeline.run_loop import LoopContext, execute_with_cleanup, resolve_initial_state
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.prompts.commit_review import commit_review_diff
from ralph.workspace.scope import WorkspaceScope
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from ralph.policy.models import PolicyBundle

pytestmark = [pytest.mark.timeout_seconds(10), pytest.mark.required_auto_integrate_e2e]

_DEFAULTS_DIR = Path(__file__).resolve().parents[2] / "ralph" / "policy" / "defaults"
_COMMAND_LIST_ENV = "RALPH_COMMIT_COMMAND_START_FILES"

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_list_of_a_killed_commit_command_is_reclaimed_once_its_owner_is_dead": (
        "a new record next to the folder holds its inode, so the test now overwrites only the two "
        "records that name the owner"
    ),
}


def _bundle() -> PolicyBundle:
    return load_policy(_DEFAULTS_DIR)


def _init_repo(tmp_path: Path) -> Repo:
    repo = Repo.init(tmp_path)
    repo.config_writer().set_value("user", "name", "Gate Test").release()
    repo.config_writer().set_value("user", "email", "gate@example.com").release()
    actor = Actor("Gate Test", "gate@example.com")
    tracked_file = tmp_path / "app.py"
    tracked_file.write_text("print('hello')", encoding="utf-8")
    auto_seed_default_git_exclude(tmp_path)
    repo.index.add(["app.py"])
    repo.index.commit("initial commit", author=actor, committer=actor)
    return repo


@pytest.fixture(scope="module")
def _repo_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    template_root = tmp_path_factory.mktemp("commit-review-gate-template")
    _init_repo(template_root)
    return template_root


@pytest.fixture
def init_repo(_repo_template: Path) -> Callable[[Path], Repo]:

    def _materialize(path: Path) -> Repo:
        shutil.copytree(_repo_template, path, dirs_exist_ok=True)
        return Repo(path)

    return _materialize


def _create_commit_message_artifact(repo_root: Path, message: str = "feat: good change") -> Path:
    artifact = repo_root / ".agent" / "artifacts" / "commit_message.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(
        f"---\ntype: commit\nsubject: {message}\n---\n",
        encoding="utf-8",
    )
    return artifact


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _repo_that_hides_new_files(tmp_path: Path, init_repo: Callable[[Path], Repo]) -> Repo:
    repo = init_repo(tmp_path)
    repo.git.config("status.showUntrackedFiles", "no")
    _write(tmp_path, {"notes/mine.txt": "private", "[a]*.txt": "private"})
    start_run_baseline(tmp_path)
    return repo


@pytest.mark.parametrize("tracked_change", [False, True])
def test_only_new_files_of_this_run_are_committed_when_git_hides_new_files(
    tmp_path: Path, init_repo: Callable[[Path], Repo], *, tracked_change: bool
) -> None:
    repo = _repo_that_hides_new_files(tmp_path, init_repo)
    assert is_empty_commit_phase(tmp_path) is True
    created = {"src/fresh.py": "print('new')", "[b]*.py": "print('odd name')"}
    changed = {"app.py": "print('changed')"} if tracked_change else {}
    _write(tmp_path, {**created, **changed})
    expected = sorted({**created, **changed})

    assert is_empty_commit_phase(tmp_path) is False
    assert has_uncommitted_changes(tmp_path)
    assert sorted(list_changed_paths(tmp_path)) == expected
    pending = commit_review_diff(tmp_path)
    assert "src/fresh.py" in pending
    assert "mine.txt" not in pending
    session = MockSession({GIT_STATUS_READ_CAPABILITY})
    for params in ({}, {"format": "compact"}):
        shown = "".join(
            str(block)
            for block in handle_git_status(session, MockWorkspaceRoot(tmp_path), params).content
        )
        assert "src/fresh.py" in shown
        assert "mine.txt" not in shown

    seal = seal_pending(tmp_path, run_id="run-602", iteration="0")
    event = execute_commit_effect(
        CommitEffect(
            message_file=str(_create_commit_message_artifact(tmp_path)),
            expected_tree_sha=seal.tree_sha,
            approved_base_sha=seal.base_sha,
        ),
        tmp_path,
    )

    assert event == PipelineEvent.COMMIT_SUCCESS
    assert sorted(repo.head.commit.stats.files) == expected
    assert is_empty_commit_phase(tmp_path) is True


@contextlib.contextmanager
def _warnings() -> Iterator[list[str]]:
    said: list[str] = []
    sink = logger.add(said.append, level="WARNING", format="{message}")
    try:
        yield said
    finally:
        logger.remove(sink)


def test_a_user_hears_once_how_many_hidden_files_are_left_out(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    with _warnings() as said:
        _repo_that_hides_new_files(tmp_path, init_repo)
        _write(tmp_path, {"fresh.py": "print('new')"})
        seal_pending(tmp_path, run_id="run-603", iteration="0")

    assert len(said) == 1
    assert said[0].startswith("2 untracked file(s)")
    assert "status.showUntrackedFiles=no" in said[0]
    assert "`git add <file>`" in said[0]
    assert list_changed_paths(tmp_path) == ["fresh.py"]


def _start_run(root: Path, state: PipelineState | None) -> None:
    resolve_initial_state(
        config=UnifiedConfig(),
        policy_bundle=_bundle(),
        initial_state=state,
        counter_overrides=None,
        pipeline_deps=None,
        pro_hooks=None,
        state_factory=None,
        workspace_root=root,
    )


def _run_commit_command(
    root: Path, monkeypatch: pytest.MonkeyPatch, during: Callable[[], object]
) -> None:
    def observe(_root: Path) -> str:
        during()
        return ""

    monkeypatch.setattr(commit_command, "find_repo_root", lambda: root)
    monkeypatch.setattr(commit_command, "load_config", lambda *_a, **_k: UnifiedConfig())
    monkeypatch.setattr(commit_command, "working_tree_diff", observe)
    commit_command.commit_plumbing(
        options=commit_command.CommitPlumbingOptions(generate_commit_msg=True)
    )


def _start_commit_command(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _NoAgents:
        @classmethod
        def from_config(cls, _config: object) -> object:
            raise click.Abort

    monkeypatch.setattr(commit_command, "find_repo_root", lambda: root)
    monkeypatch.setattr(commit_command, "load_config", lambda *_a, **_k: UnifiedConfig())
    monkeypatch.setattr(commit_command, "working_tree_diff", lambda _root: "a change")
    monkeypatch.setattr(commit_command, "AgentRegistry", _NoAgents)
    with contextlib.suppress(click.Abort):
        commit_command.commit_plumbing(
            options=commit_command.CommitPlumbingOptions(generate_commit_msg=True)
        )


def test_a_run_notes_which_files_were_here_before(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    init_repo(tmp_path).git.config("status.showUntrackedFiles", "no")
    _write(tmp_path, {"mine.txt": "private"})

    _start_run(tmp_path, None)

    _write(tmp_path, {"fresh.py": "print('new')"})
    assert list_changed_paths(tmp_path) == ["fresh.py"]


def test_a_resumed_run_still_knows_its_own_new_files_after_a_commit_command(
    tmp_path: Path, init_repo: Callable[[Path], Repo], monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo_that_hides_new_files(tmp_path, init_repo)
    expected: list[str] = []
    for name in ("first.py", "second.py"):
        _write(tmp_path, {name: "print('new')"})
        expected.append(name)
        with monkeypatch.context() as patch:
            _start_commit_command(tmp_path, patch)
        _start_run(tmp_path, PipelineState(phase="development"))
        assert sorted(list_changed_paths(tmp_path)) == expected


def test_a_commit_command_leaves_out_the_files_of_a_stopped_run_and_says_so(
    tmp_path: Path, init_repo: Callable[[Path], Repo], monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo_that_hides_new_files(tmp_path, init_repo)
    _write(tmp_path, {"first.py": "print('new')"})
    seen: list[list[str]] = []

    def observe() -> None:
        _write(tmp_path, {"during.py": "print('new')"})
        seen.append(list_changed_paths(tmp_path))

    with _warnings() as said:
        _run_commit_command(tmp_path, monkeypatch, observe)

    assert seen == [["during.py"]]
    assert said[0].startswith("3 untracked file(s)")
    assert "`git add <file>`" in said[0]


def test_nothing_is_committed_silently_when_the_setting_is_switched_on_during_a_run(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    repo = init_repo(tmp_path)
    _write(tmp_path, {"mine.txt": "private"})
    start_run_baseline(tmp_path)
    _write(tmp_path, {"fresh.py": "print('new')", "app.py": "print('changed')"})
    repo.git.config("status.showUntrackedFiles", "no")

    with _warnings() as said:
        seal = seal_pending(tmp_path, run_id="run-606", iteration="0")
        assert list_changed_paths(tmp_path) == ["app.py"]

    assert [entry.path for entry in diff_tree(tmp_path, seal.ref)] == ["app.py"]
    assert len(said) == 1
    assert said[0].startswith("2 untracked file(s)")
    assert "commits none of them" in said[0]
    assert "`git add <file>`" in said[0]


def test_a_new_run_does_not_use_the_list_of_an_earlier_one(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    repo = _repo_that_hides_new_files(tmp_path, init_repo)
    _write(tmp_path, {"between.txt": "private"})
    repo.git.config("status.showUntrackedFiles", "normal")
    start_run_baseline(tmp_path)
    repo.git.config("status.showUntrackedFiles", "no")

    assert list_changed_paths(tmp_path) == []


def test_files_that_were_here_stay_out_when_they_are_changed_renamed_or_recreated(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    init_repo(tmp_path).git.config("status.showUntrackedFiles", "no")
    names = ("changed.txt", "renamed.txt", "recreated.txt", "staged.txt", "same.txt")
    _write(tmp_path, dict.fromkeys(names, "private"))
    start_run_baseline(tmp_path)
    _write(tmp_path, {"changed.txt": "private and more"})
    (tmp_path / "renamed.txt").rename(tmp_path / "moved.txt")
    (tmp_path / "recreated.txt").unlink()
    _write(tmp_path, {"recreated.txt": "written again", "fresh.py": "print('new')"})
    with Repo(tmp_path) as repo:
        repo.git.add("staged.txt")

    assert sorted(list_changed_paths(tmp_path)) == ["fresh.py", "staged.txt"]
    with _warnings() as said:
        finish_run_baseline(tmp_path, completed=True)

    assert len(said) == 1
    assert said[0].startswith("2 untracked file(s) that were here before the run changed")
    assert "changed.txt, recreated.txt." in said[0]
    assert "status.showUntrackedFiles=no" in said[0]
    assert "`git add <file>`" in said[0]


class _StoppedError(Exception):
    pass


@pytest.mark.parametrize("stopped", [False, True])
def test_only_a_completed_run_removes_its_list(
    tmp_path: Path, init_repo: Callable[[Path], Repo], *, stopped: bool
) -> None:
    repo = _repo_that_hides_new_files(tmp_path, init_repo)
    baseline = Path(repo.git_dir) / "ralph-run-start-files"
    assert baseline.exists()
    _write(tmp_path, {"notes/mine.txt": "private and more"})
    state = PipelineState(phase="complete", rebase=RebaseState(recovery_record_retained=stopped))
    context = LoopContext(
        policy_bundle=_bundle(),
        workspace_scope=WorkspaceScope(tmp_path),
        config=UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}}),
        active_display=MagicMock(),
        display_context=MagicMock(),
        effective_verbosity=MagicMock(),
        registry={},
        effective_pipeline_subscriber=None,
        controller=MagicMock(),
        config_path=None,
        cli_overrides={},
        monitor_stop=None,
        connectivity_monitor=MagicMock(),
        sleep=MagicMock(side_effect=_StoppedError),
        is_quiet=True,
        latest_state=[state],
        process_teardown=lambda: None,
    )

    with _warnings() as said, contextlib.suppress(_StoppedError):
        execute_with_cleanup(state, context, "complete", lambda: None, lambda: None, lambda: None)

    assert baseline.exists() is stopped
    assert [line for line in said if "changed during the run" in line and "mine.txt" in line]


def test_each_worktree_has_its_own_list_and_nothing_of_it_is_pushed(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    main = tmp_path / "main"
    main.mkdir()
    repo = _repo_that_hides_new_files(main, init_repo)
    second = tmp_path / "second"
    repo.git.worktree("add", str(second), "-b", "second")
    _write(second, {"other.txt": "private"})
    start_run_baseline(second)
    _write(second, {"fresh.py": "print('new')"})

    assert list_changed_paths(second) == ["fresh.py"]
    assert list_changed_paths(main) == []
    mirror = tmp_path / "mirror.git"
    Repo.init(mirror, bare=True)
    repo.git.push("--mirror", str(mirror))
    assert "run-start" not in Repo(mirror).git.for_each_ref()


def test_without_the_setting_nothing_is_noted_and_new_files_are_committed_as_before(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    repo = init_repo(tmp_path)
    _write(tmp_path, {"early.py": "print('early')"})
    before = sorted(path.name for path in Path(repo.git_dir).iterdir())

    with _warnings() as said:
        start_run_baseline(tmp_path)

    assert sorted(path.name for path in Path(repo.git_dir).iterdir()) == before
    assert said == []
    seal = seal_pending(tmp_path, run_id="run-604", iteration="0")
    assert [entry.path for entry in diff_tree(tmp_path, seal.ref)] == ["early.py"]


def test_a_run_that_noted_the_files_keeps_them_out_when_the_setting_is_switched_off(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    repo = _repo_that_hides_new_files(tmp_path, init_repo)
    repo.git.config("status.showUntrackedFiles", "normal")

    with _warnings() as said:
        assert is_empty_commit_phase(tmp_path) is True
        assert not has_uncommitted_changes(tmp_path)
        assert "mine.txt" not in commit_review_diff(tmp_path)
        _write(tmp_path, {"src/fresh.py": "print('new')"})
        assert has_uncommitted_changes(tmp_path)
        assert list_changed_paths(tmp_path) == ["src/fresh.py"]
        pending = commit_review_diff(tmp_path)
        seal = seal_pending(tmp_path, run_id="run-608", iteration="0")
        stage_all(tmp_path)

    assert "src/fresh.py" in pending
    assert "mine.txt" not in pending
    assert [entry.path for entry in diff_tree(tmp_path, seal.ref)] == ["src/fresh.py"]
    assert repo.git.diff("--cached", "--name-only").splitlines() == ["src/fresh.py"]
    assert len(said) == 1
    assert said[0].startswith("2 untracked file(s)")
    assert "notes/mine.txt" in said[0]
    assert "status.showUntrackedFiles" in said[0]
    assert "`git add <file>`" in said[0]


def test_agents_see_each_new_file_once_after_the_setting_is_switched_off(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    repo = _repo_that_hides_new_files(tmp_path, init_repo)
    repo.git.config("status.showUntrackedFiles", "normal")
    _write(tmp_path, {"fresh.py": "print('new')"})

    def shown(params: dict[str, object]) -> str:
        session = MockSession({GIT_STATUS_READ_CAPABILITY})
        result = handle_git_status(session, MockWorkspaceRoot(tmp_path), params)
        return "".join(str(block) for block in result.content)

    assert shown({}).count("fresh.py") == 1
    assert '"changed_count": 3' in shown({"format": "compact"})


def test_a_commit_command_ignores_the_list_of_a_stopped_run_when_nothing_is_hidden(
    tmp_path: Path, init_repo: Callable[[Path], Repo], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo_that_hides_new_files(tmp_path, init_repo)
    repo.git.config("status.showUntrackedFiles", "all")
    seen: list[list[str]] = []

    _run_commit_command(
        tmp_path, monkeypatch, lambda: seen.append(sorted(list_changed_paths(tmp_path)))
    )

    assert seen == [["[a]*.txt", "notes/mine.txt"]]


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_a_terminated_commit_command_removes_its_list_first(
    tmp_path: Path,
    init_repo: Callable[[Path], Repo],
    monkeypatch: pytest.MonkeyPatch,
    signum: signal.Signals,
) -> None:
    _repo_that_hides_new_files(tmp_path, init_repo)
    there: list[bool] = []
    listing: list[Path] = []

    def observe() -> None:
        listing.append(Path(os.environ[_COMMAND_LIST_ENV]))
        there.append(listing[0].exists())
        signal.raise_signal(signum)

    before = signal.signal(signum, lambda _signum, _frame: there.append(listing[0].exists()))
    try:
        _run_commit_command(tmp_path, monkeypatch, observe)
    finally:
        signal.signal(signum, before)

    assert there == [True, False]


def test_the_list_of_a_killed_commit_command_is_reclaimed_once_its_owner_is_dead(
    tmp_path: Path, init_repo: Callable[[Path], Repo], monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo_that_hides_new_files(tmp_path, init_repo)
    root = tmp_path / "t"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    kept: list[bool] = []

    def observe() -> None:
        directory = Path(os.environ[_COMMAND_LIST_ENV]).parent
        sweep_abandoned_private_tmpdirs(directory.parent)
        kept.append(directory.exists())
        for record in ("ralph-owner", "ralph-owner-start"):
            directory.with_name(f".{directory.name}.{record}").write_text("1 0.0", encoding="utf-8")
        sweep_abandoned_private_tmpdirs(directory.parent)
        kept.append(directory.exists())

    _run_commit_command(tmp_path, monkeypatch, observe)

    assert kept == [True, False]


@pytest.mark.parametrize("attribute", ["-diff", "binary"])
@pytest.mark.parametrize("size", ["small", "too large to scan"])
def test_the_reviewer_is_told_when_an_attribute_hides_the_text_of_a_file(
    tmp_path: Path, init_repo: Callable[[Path], Repo], attribute: str, size: str
) -> None:
    init_repo(tmp_path)
    text = "print('hidden')\n" * (1 if size == "small" else 70_000)
    _write(
        tmp_path,
        {".gitattributes": f"hidden.py {attribute}\n*.img {attribute}\n", "hidden.py": text},
    )
    (tmp_path / "picture.img").write_bytes(b"\x89PNG\0\0")
    (tmp_path / "plain.img2").write_bytes(b"\0\1")
    seal = seal_pending(tmp_path, run_id="run-600", iteration="0")
    assert "print('hidden')" not in commit_review_diff(tmp_path, seal.ref)

    report = evaluate_tripwires(diff_tree(tmp_path, seal.ref), 10, TripwireThresholds())

    told = [f.message for f in report.soft if f.category == "hidden_content"]
    assert len(told) == 1
    assert f"attribute {attribute} hides" in told[0]
    assert told[0].endswith(": hidden.py")
    assert report.hard == ()


def test_many_hidden_files_are_told_in_one_line_for_each_attribute_and_kind(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    init_repo(tmp_path)
    _write(tmp_path, {".gitattributes": "*.py -diff\n*.sql binary\n*.txt diff=probe\n"})
    names = [f"gen/f{index:03}{kind}" for index in range(40) for kind in (".py", ".sql", ".txt")]
    _write(tmp_path, dict.fromkeys(names, "text"))
    init_config = Repo(tmp_path)
    init_config.git.config("diff.probe.binary", "true")
    seal = seal_pending(tmp_path, run_id="run-605", iteration="0")

    report = evaluate_tripwires(diff_tree(tmp_path, seal.ref), 10, TripwireThresholds())

    told = [f.message for f in report.soft if f.category == "hidden_content"]
    assert [message.split(" hides it")[0].split("attribute ")[1] for message in told] == [
        "-diff",
        "binary",
        "diff=probe",
    ]
    assert all("40 ." in message and message.endswith(" and 37 more") for message in told)
    assert "gen/f000.py, gen/f001.py, gen/f002.py" in told[0]


def test_the_reviewer_reads_a_few_lines_however_many_files_are_hidden(
    tmp_path: Path, init_repo: Callable[[Path], Repo]
) -> None:
    init_repo(tmp_path)
    _write(tmp_path, {".gitattributes": "gen/** -diff\n"})
    plain = [f"gen/blob{index:03}" for index in range(50)]
    odd = [f"gen/f.kind{index:03}" for index in range(50)]
    _write(tmp_path, dict.fromkeys([*plain, *odd], "text"))
    seal = seal_pending(tmp_path, run_id="run-607", iteration="0")

    report = evaluate_tripwires(diff_tree(tmp_path, seal.ref), 10, TripwireThresholds())

    told = [f for f in report.soft if f.category == "hidden_content"]
    assert len(told) == 5
    assert "50 text file(s) without an extension" in told[0].message
    assert "47 text file(s) of other kinds" in told[-1].message
    assert sum(finding.count or 0 for finding in told) == 100
