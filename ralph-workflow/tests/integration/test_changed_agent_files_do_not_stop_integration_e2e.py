from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from ralph.config.models import UnifiedConfig
from ralph.git import git_command_queue, held_back_files
from ralph.git.held_back_files import SAVED_AGENT_FILES_REF, holding_back_agent_files
from ralph.git.proposal_seal import seal_pending
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.pipeline.auto_integrate import (
    auto_integrate_after_commit,
    auto_integrate_on_phase_transition,
)
from ralph.pipeline.auto_integrate_planning import integrate_before_planning
from ralph.pipeline.commit_executor import execute_commit_effect
from ralph.pipeline.effects import CommitEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.rebase_state import RebaseState
from ralph.workspace.scope import WorkspaceScope
from tests._scenario_harness import capture_operator_lines
from tests._scenario_harness import git as _git

pytestmark = [pytest.mark.required_auto_integrate_e2e, pytest.mark.timeout_seconds(30)]

_FILES = (
    ".agent/settings.toml",
    ".agent/PLAN.md",
    ".agent/odd [name] *.md",
    ".agent/removed-by-main.md",
    ".agent/deleted-by-user.md",
    ".agent/run.sh",
    ".agent/untouched.md",
)
_MINE = {
    ".agent/settings.toml": "mine\n",
    ".agent/PLAN.md": "my plan\n",
    ".agent/odd [name] *.md": "mine\n",
    ".agent/removed-by-main.md": "mine\n",
    ".agent/run.sh": "mine\n",
}


def _write(root: Path, name: str, text: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding="utf-8")


def _commit(root: Path, name: str, text: str) -> None:
    _write(root, name, text)
    _git(root, "add", "--force", "--", name)
    _git(root, "commit", "--quiet", "-m", f"change {name}")


@pytest.fixture
def main(tmp_git_repo: Path) -> Path:
    _git(tmp_git_repo, "config", "core.excludesFile", os.devnull)
    _git(tmp_git_repo, "checkout", "--quiet", "-B", "main")
    for name in _FILES:
        _write(tmp_git_repo, name, "tracked\n")
    _write(tmp_git_repo, "plain.toml", "tracked\n")
    _git(tmp_git_repo, "add", "--force", "--all", ".agent", "plain.toml")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "track agent files")
    return tmp_git_repo


@pytest.fixture
def run(main: Path, tmp_path: Path) -> Path:
    worktree = tmp_path / "run"
    _git(main, "worktree", "add", "--quiet", "-b", "run", str(worktree))
    return worktree


def _config() -> UnifiedConfig:
    return UnifiedConfig.model_validate(
        {"general": {"auto_integrate_enabled": True, "auto_integrate_target": "main"}}
    )


def _change_agent_files(root: Path) -> None:
    for name, text in _MINE.items():
        _write(root, name, text)
    (root / ".agent/run.sh").chmod(0o755)
    (root / ".agent/deleted-by-user.md").unlink()


def _main_changes_them_too(main: Path) -> None:
    for name in (".agent/settings.toml", ".agent/odd [name] *.md", ".agent/untouched.md"):
        _write(main, name, "from main\n")
    _git(main, "rm", "--quiet", ".agent/removed-by-main.md")
    _git(main, "add", "--force", "--all", ".agent")
    _git(main, "commit", "--quiet", "-m", "change the same agent files")


def _agent_files(root: Path) -> dict[str, str]:
    return {name: (root / name).read_text() for name in _FILES if (root / name).exists()}


def _leftovers(root: Path) -> tuple[list[str], bool, bool]:
    skipped = [line for line in _git(root, "ls-files", "-v").splitlines() if line[0] == "S"]
    sparse = root / _git(root, "rev-parse", "--git-path", "info/sparse-checkout")
    saved = _git(root, "for-each-ref", "--format=%(refname)", SAVED_AGENT_FILES_REF)
    state = root / _git(root, "rev-parse", "--git-path", "ralph-held-back.json")
    return skipped, sparse.exists() or state.exists(), bool(saved)


def _assert_landed_with_my_files_untouched(main: Path, run: Path) -> None:
    assert _git(run, "rev-list", "--count", "run..main") == "0"
    assert _agent_files(run) == {**_MINE, ".agent/untouched.md": "from main\n"}
    assert os.access(run / ".agent/run.sh", os.X_OK)
    assert _git(run, "show", "HEAD:.agent/settings.toml") == "from main"
    assert ".agent/removed-by-main.md" not in _git(run, "ls-files", ".agent")
    assert _git(run, "diff", "--name-only").splitlines() == [
        ".agent/PLAN.md",
        ".agent/deleted-by-user.md",
        ".agent/odd [name] *.md",
        ".agent/run.sh",
        ".agent/settings.toml",
    ]
    assert _git(run, "diff", "--cached", "--name-only") == ""
    assert _leftovers(run) == ([], False, False)


def test_every_round_lands_while_a_tracked_agent_file_stays_changed(main: Path, run: Path) -> None:
    _write(run, ".agent/settings.toml", "mine\n")
    config, scope, state = _config(), WorkspaceScope(run), RebaseState()
    message = run / ".agent/artifacts/commit_message.md"
    for number in range(4):
        _commit(main, f"main{number}.txt", "x")
        _write(run, f"work{number}.txt", "x")
        seal = seal_pending(run, "run", number)
        _write(
            run,
            str(message.relative_to(run)),
            "---\ntype: commit\nsubject: feat: add some work\n---\n\n"
            f"## Files\n\n- [F1] work{number}.txt\n",
        )
        committed = execute_commit_effect(
            CommitEffect(
                message_file=str(message),
                expected_tree_sha=seal.tree_sha,
                approved_base_sha=seal.base_sha,
            ),
            run,
        )
        assert committed == PipelineEvent.COMMIT_SUCCESS
        state = auto_integrate_after_commit(config, scope, state) or state
        assert state.fast_forwarded, state.last_reason
        assert _git(main, "rev-parse", "main") == _git(run, "rev-parse", "HEAD")
        assert (run / ".agent/settings.toml").read_text() == "mine\n"

    assert _git(main, "rev-list", "--count", "main..run") == "0"
    assert _leftovers(run) == ([], False, False)


@pytest.mark.parametrize(
    "integrate",
    [auto_integrate_after_commit, auto_integrate_on_phase_transition, integrate_before_planning],
)
def test_main_wins_in_the_history_and_the_local_version_stays_on_disk(
    main: Path, run: Path, integrate: object
) -> None:
    assert callable(integrate)
    _commit(run, "work.txt", "x")
    _change_agent_files(run)
    _main_changes_them_too(main)

    state = integrate(_config(), WorkspaceScope(run), RebaseState())

    assert isinstance(state, RebaseState)
    assert state.fast_forwarded, state.last_reason
    _assert_landed_with_my_files_untouched(main, run)


def test_a_changed_agent_file_where_main_is_checked_out_does_not_stop_integration(
    main: Path, run: Path
) -> None:
    _commit(run, "work.txt", "x")
    _change_agent_files(main)

    state = auto_integrate_after_commit(_config(), WorkspaceScope(run), RebaseState())

    assert state is not None and state.fast_forwarded
    assert _git(main, "rev-parse", "main") == _git(run, "rev-parse", "HEAD")
    assert _agent_files(main) == {**_MINE, ".agent/untouched.md": "tracked\n"}


def test_a_staged_agent_file_does_not_stop_integration(main: Path, run: Path) -> None:
    _commit(run, "work.txt", "x")
    _write(run, ".agent/settings.toml", "mine\n")
    _write(run, ".agent/new.md", "mine\n")
    _git(run, "add", "--force", ".agent")
    _commit(main, ".agent/new.md", "from main\n")

    state = auto_integrate_after_commit(_config(), WorkspaceScope(run), RebaseState())

    assert state is not None and state.fast_forwarded
    assert (run / ".agent/new.md").read_text() == "mine\n"
    assert _git(run, "show", "HEAD:.agent/new.md") == "from main"
    assert _git(run, "status", "--porcelain").splitlines() == [
        "M .agent/new.md",
        " M .agent/settings.toml",
    ]


@pytest.mark.parametrize("first", [integrate_before_planning, auto_integrate_after_commit])
def test_another_changed_file_still_waits_and_the_operator_reads_why(
    main: Path, run: Path, first: object
) -> None:
    assert callable(first)
    _commit(run, "work.txt", repr(first))
    _change_agent_files(run)
    _write(run, "plain.toml", "mine\n")
    _commit(main, "main.txt", "x")
    before = _git(run, "status", "--porcelain")

    with capture_operator_lines() as lines:
        states = [
            integrate(_config(), WorkspaceScope(run), RebaseState())
            for integrate in (first, integrate_before_planning, auto_integrate_after_commit)
        ]

    assert not any(state is not None and state.fast_forwarded for state in states)
    waits = [line.content for line in lines if "waits" in line.content]
    assert len(waits) == 1
    assert "main" in waits[0] and "plain.toml" in waits[0] and ".agent" not in waits[0]
    assert _git(run, "status", "--porcelain") == before
    assert _leftovers(run) == ([], False, False)


class _Killed(BaseException):
    pass


_STEPS_OF_AN_INTEGRATION = 22


@pytest.mark.parametrize("calls", range(_STEPS_OF_AN_INTEGRATION))
def test_a_kill_at_any_moment_loses_nothing(
    main: Path,
    run: Path,
    monkeypatch: pytest.MonkeyPatch,
    calls: int,
) -> None:
    _commit(run, "work.txt", "x")
    _change_agent_files(run)
    _main_changes_them_too(main)
    left = [calls]

    def killed_after(step: Callable[..., object]) -> Callable[..., object]:
        def run_step(*args: object, **kwargs: object) -> object:
            if left[0] < 0:
                raise _Killed
            result = step(*args, **kwargs)
            left[0] -= 1
            if left[0] < 0:
                raise _Killed
            return result

        return run_step

    def integrate() -> None:
        with holding_back_agent_files(run):
            if _git(run, "rev-list", "--count", "run..main") != "0":
                run_git(("rebase", "main"), cwd=run, label="git-test")

    with monkeypatch.context() as killing:
        for owner, name in (
            (git_command_queue, "route_run_git"),
            (held_back_files, "atomic_write_bytes_if_changed"),
            (type(DEFAULT_FILE_BACKEND), "unlink"),
        ):
            killing.setattr(owner, name, killed_after(getattr(owner, name)))
        with pytest.raises(_Killed):
            integrate()
    is_last_call = calls == _STEPS_OF_AN_INTEGRATION - 1
    if is_last_call:
        assert _leftovers(run) == ([], False, False)
    else:
        saved = _git(run, "for-each-ref", "--format=%(refname)", SAVED_AGENT_FILES_REF)
        if not (run / ".agent/removed-by-main.md").exists():
            assert saved
            blob = f"{SAVED_AGENT_FILES_REF}:.agent%2Fremoved-by-main.md"
            assert _git(run, "show", blob) == "mine"
        on_disk = _agent_files(run)
        assert {**_MINE, **on_disk}.items() >= _MINE.items()

    integrate()

    _assert_landed_with_my_files_untouched(main, run)


def test_a_kill_while_a_file_comes_back_does_not_leave_half_of_it(
    main: Path, run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(run, "work.txt", "x")
    _change_agent_files(run)
    _main_changes_them_too(main)
    write_bytes = type(DEFAULT_FILE_BACKEND).write_bytes

    def killed_half_way(backend: object, path: Path, content: bytes) -> None:
        if path.name.startswith((".ralph-write", "removed-by-main")):
            path.write_bytes(content[:2])
            raise _Killed
        write_bytes(DEFAULT_FILE_BACKEND, path, content)

    def rebase() -> None:
        with holding_back_agent_files(run):
            run_git(("rebase", "main"), cwd=run, label="git-test")

    with monkeypatch.context() as killing:
        killing.setattr(type(DEFAULT_FILE_BACKEND), "write_bytes", killed_half_way)
        with pytest.raises(_Killed):
            rebase()
    rebase()

    assert _agent_files(run).items() >= _MINE.items()


def test_an_unfinished_rebase_keeps_the_files_held_back(main: Path, run: Path) -> None:
    _commit(run, "work.txt", "run\n")
    _change_agent_files(run)
    _main_changes_them_too(main)
    _commit(main, "work.txt", "main\n")

    with holding_back_agent_files(run):
        assert run_git(("rebase", "main"), cwd=run, label="git-test").returncode != 0
    assert _agent_files(run).items() >= {".agent/settings.toml": "mine\n"}.items()
    with holding_back_agent_files(run):
        assert run_git(("rebase", "--abort"), cwd=run, label="git-test").returncode == 0

    assert _agent_files(run) == {**_MINE, ".agent/untouched.md": "tracked\n"}
    assert _leftovers(run) == ([], False, False)


def test_the_file_of_an_interrupted_run_survives_a_removal_by_main(main: Path, run: Path) -> None:
    _commit(run, "work.txt", "run\n")
    _write(run, ".agent/removed-by-main.md", "mine\n")
    _main_changes_them_too(main)
    _commit(main, "work.txt", "main\n")

    with holding_back_agent_files(run):
        run_git(("rebase", "main"), cwd=run, label="git-test")
    assert not (run / ".agent/removed-by-main.md").exists()
    with holding_back_agent_files(run):
        run_git(("rebase", "--skip"), cwd=run, label="git-test")

    assert (run / ".agent/removed-by-main.md").read_text() == "mine\n"
    assert _git(run, "ls-files", ".agent/removed-by-main.md") == ""
    assert _leftovers(run) == ([], False, False)


def _git_file(root: Path, name: str) -> Path:
    return root / _git(root, "rev-parse", "--git-path", name)


def _sparse_file(root: Path) -> Path:
    file = _git_file(root, "info/sparse-checkout")
    file.parent.mkdir(parents=True, exist_ok=True)
    return file


@pytest.mark.parametrize("before", [b"", b"/*\n!/docs/\n", b"/*\r\n!/a", b"# \xff\n/*\n\n"])
def test_a_sparse_checkout_file_of_the_user_comes_back_unchanged(run: Path, before: bytes) -> None:
    sparse = _sparse_file(run)
    sparse.write_bytes(before)
    _write(run, ".agent/settings.toml", "mine\n")

    with holding_back_agent_files(run):
        assert _git(run, "status", "--porcelain") == ""

    assert sparse.read_bytes() == before
    assert _git(run, "status", "--porcelain") == "M .agent/settings.toml"


@pytest.mark.parametrize(
    ("before", "command", "after"),
    [
        (None, ("add", "/docs/x"), b"/docs/x\n"),
        (b"/src/", ("add", "/docs/x"), b"/src/\n/docs/x\n"),
        (b"/src/\n", ("set", "--no-cone", "/.agent/", "/docs/"), b"/.agent/\n/docs/\n"),
        (b"/src/\n", ("reapply",), b"/src/\n"),
    ],
)
def test_a_sparse_checkout_command_during_the_hold_loses_neither_side(
    main: Path, run: Path, before: bytes | None, command: tuple[str, ...], after: bytes
) -> None:
    sparse = _sparse_file(run)
    if before is not None:
        sparse.write_bytes(before)
    _change_agent_files(run)
    _commit(main, "main.txt", "x")

    with holding_back_agent_files(run):
        _git(run, "config", "core.sparseCheckout", "true")
        _git(run, "sparse-checkout", *command)
        assert _agent_files(run).items() >= _MINE.items()
        run_git(("rebase", "main"), cwd=run, label="git-test")
        assert _agent_files(run).items() >= _MINE.items()

    assert sparse.read_bytes() == after
    assert _agent_files(run).items() >= _MINE.items()
    assert not _git_file(run, "ralph-held-back.json").exists()
    assert _git(run, "for-each-ref", SAVED_AGENT_FILES_REF) == ""


_HELD = "/*\n!/.agent/PLAN.md\n!/.agent/settings.toml\n"


def _hold_two_files(run: Path) -> None:
    _write(run, ".agent/PLAN.md", "my plan\n")
    _write(run, ".agent/settings.toml", "mine\n")


@pytest.mark.parametrize(
    ("edited", "after"),
    [
        (f"/new\n{_HELD}", "/new\n/*\n!/docs/"),
        (f"# mine\n\n/*\n/new\n{_HELD}", "# mine\n\n/*\n/new\n/*\n!/docs/"),
        (f"{_HELD}/new\n", "/*\n!/docs/\n/new\n"),
        (_HELD.replace("!/.agent/s", "/new\n!/.agent/s"), "/*\n!/docs/\n/new\n"),
        (
            "/a\n/*\n/b\n!/.agent/PLAN.md\n!/.agent/settings.toml\n/c",
            "/a\n/*\n!/docs/\n/b\n/c",
        ),
        (f"{_HELD}!/.agent/PLAN.md\n", "/*\n!/docs/\n!/.agent/PLAN.md\n"),
        ("/*\n!/.agent/settings.toml\n/new\n", "/*\n!/docs/\n/new\n"),
    ],
    ids=[
        "above",
        "above-with-everything",
        "below",
        "between",
        "everywhere",
        "same-line",
        "removed",
    ],
)
def test_lines_the_user_writes_during_the_hold_join_the_earlier_ones(
    run: Path, edited: str, after: str
) -> None:
    sparse = _sparse_file(run)
    sparse.write_text("/*\n!/docs/", encoding="utf-8")
    _hold_two_files(run)

    with capture_operator_lines() as lines, holding_back_agent_files(run):
        assert sparse.read_text() == _HELD
        sparse.write_text(edited, encoding="utf-8")

    assert sparse.read_text() == after
    assert not [line for line in lines if "sparse-checkout" in line.content]


@pytest.mark.parametrize(
    "edited",
    [
        "/new\n",
        "!/.agent/settings.toml\n/new\n",
        "/*\n!/.agent/settings.toml\n!/.agent/PLAN.md\n",
        _HELD + _HELD,
        _HELD.replace("\n", "\r\n"),
        None,
    ],
    ids=["replaced", "start-missing", "other-order", "twice", "other-line-ends", "deleted"],
)
def test_when_the_own_lines_are_unclear_nothing_is_changed_and_the_user_reads_why(
    run: Path, edited: str | None
) -> None:
    sparse = _sparse_file(run)
    sparse.write_bytes(b"# \xff\n/src/\n")
    _hold_two_files(run)

    with capture_operator_lines() as lines, holding_back_agent_files(run):
        if edited is None:
            sparse.unlink()
        else:
            sparse.write_bytes(edited.encode())

    assert (sparse.read_bytes() if sparse.exists() else None) == (edited and edited.encode())
    [said] = [line.content for line in lines if "sparse-checkout" in line.content]
    saved = sparse.with_name("sparse-checkout.before-ralph")
    assert str(saved) in said
    assert saved.read_bytes() == b"# \xff\n/src/\n"
    assert _git(run, "diff", "--name-only").splitlines() == [
        ".agent/PLAN.md",
        ".agent/settings.toml",
    ]


def test_a_line_above_survives_a_second_hold_during_an_unfinished_rebase(
    main: Path, run: Path
) -> None:
    sparse = _sparse_file(run)
    sparse.write_text("/src/\n", encoding="utf-8")
    _commit(main, "plain.toml", "from main\n")
    _commit(run, "plain.toml", "from run\n")
    _write(run, ".agent/settings.toml", "mine\n")
    with holding_back_agent_files(run):
        run_git(("rebase", "main"), cwd=run, label="git-test")
    sparse.write_text(f"/new\n{sparse.read_text()}", encoding="utf-8")
    _write(run, ".agent/PLAN.md", "my plan\n")

    with holding_back_agent_files(run):
        assert sparse.read_text() == f"/new\n{_HELD}"
        run_git(("rebase", "--abort"), cwd=run, label="git-test")

    assert sparse.read_text() == "/new\n/src/\n"
    assert _leftovers(run)[0] == []


def test_a_kill_after_the_release_of_the_sparse_file_does_not_double_the_lines_of_the_user(
    run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sparse = _sparse_file(run)
    sparse.write_text(f"{_HELD}#c\n", encoding="utf-8")
    _hold_two_files(run)

    def killed(*args: object, **kwargs: object) -> None:
        raise _Killed

    with monkeypatch.context() as killing, pytest.raises(_Killed), holding_back_agent_files(run):
        sparse.write_text(f"{_HELD}/new\n", encoding="utf-8")
        killing.setattr(type(DEFAULT_FILE_BACKEND), "unlink", killed)
    assert _git_file(run, "ralph-held-back.json").exists()

    with holding_back_agent_files(run):
        pass

    assert sparse.read_text() == f"{_HELD}#c\n/new\n"


@pytest.mark.parametrize("damage", [None, b"", b"{", b"[]", b'{"version": 2}', b"\xff"])
def test_a_lost_or_damaged_list_is_taken_from_its_copy(
    main: Path, run: Path, damage: bytes | None
) -> None:
    _commit(run, "work.txt", "x")
    _change_agent_files(run)
    _main_changes_them_too(main)
    state = _git_file(run, "ralph-held-back.json")

    with capture_operator_lines() as lines, holding_back_agent_files(run):
        if damage is None:
            state.unlink()
        else:
            state.write_bytes(damage)
        run_git(("rebase", "main"), cwd=run, label="git-test")

    said = [line.content for line in lines if str(state) in line.content]
    assert len(said) == 1
    assert "nothing is lost" in said[0]
    with holding_back_agent_files(run):
        run_git(("rebase", "main"), cwd=run, label="git-test")
    _assert_landed_with_my_files_untouched(main, run)


def test_a_damaged_list_without_a_copy_changes_nothing_and_says_what_to_do(run: Path) -> None:
    _write(run, ".agent/settings.toml", "mine\n")
    state = _git_file(run, "ralph-held-back.json")
    state.write_text("{")
    _git(run, "update-index", "--skip-worktree", ".agent/settings.toml")

    with capture_operator_lines() as lines, holding_back_agent_files(run):
        pass

    assert len(lines) == 1
    for part in (str(state), ".agent/settings.toml", "--no-skip-worktree"):
        assert part in lines[0].content
    assert state.read_text() == "{"
    assert _agent_files(run)[".agent/settings.toml"] == "mine\n"

    _git(run, "update-index", "--no-skip-worktree", ".agent/settings.toml")
    with holding_back_agent_files(run):
        assert _git(run, "status", "--porcelain") == ""
    assert _git(run, "status", "--porcelain") == "M .agent/settings.toml"
    assert _leftovers(run) == ([], False, False)
