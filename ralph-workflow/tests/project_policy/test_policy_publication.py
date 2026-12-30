from __future__ import annotations

import json
import threading
from hashlib import sha256
from typing import TYPE_CHECKING

import pytest
from git import Repo
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.git.commit_result import CommitCreationResult
from ralph.git.scoped_auto_commit import list_dirty_paths
from ralph.pipeline.state import PipelineState
from ralph.project_policy import (
    cli_integration,
    finalization,
    markers,
    publication,
    round_landing,
)
from ralph.project_policy.models import ReadinessResult, ReadinessStatus
from ralph.project_policy.pipeline_graph import PHASE_REMEDIATION
from ralph.project_policy.policy_mode import PolicyMode
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests.project_policy.policy_corpus import seed_complete_corpus

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.project_policy.analysis import InvokePolicyAgent
    from ralph.workspace.protocol import Workspace

pytestmark = pytest.mark.subprocess_e2e

_DOC = "docs/ralph-workflow-policy/verification-policy.md"
_SCRIPT = "tools/audit_bypasses.sh"
_CONFIG = "lint.toml"
_COMMAND = f"{markers.POLICY_SCHEMA_MARKER}\nRALPH-COMMAND: sh {_SCRIPT}\n"
_ROW = "| Run every gate | Owner | outcome | {} |\n"
_FAKE_KEY = "AKIA" + "Z7XY3QWERTY12345"

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_file_commit_review_would_reject_as_a_secret_refuses_the_whole_commit": (
        "the seed was the example key from the AWS documentation, which is accepted now; "
        "the test uses a key that is not a documented example"
    ),
}


def _write(root: Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _commit(root: Path, *paths: str) -> None:
    repo = Repo(root)
    try:
        repo.index.add(list(paths))
        repo.index.commit("track")
    finally:
        repo.close()


def _head(root: Path) -> tuple[str, frozenset[str]]:
    repo = Repo(root)
    try:
        commit = repo.head.commit
        return commit.hexsha, frozenset(str(path) for path in commit.stats.files)
    finally:
        repo.close()


def _git(root: Path, *args: str) -> None:
    repo = Repo(root)
    try:
        repo.git.execute(["git", *args])
    finally:
        repo.close()


def _publish(root: Path, user_owned: frozenset[str] = frozenset()) -> tuple[str, ...] | None:
    scope = WorkspaceScope(root=str(root), allowed_roots=[str(root)])
    return finalization.commit_policy_changes(scope, user_owned)


def _refused(root: Path) -> tuple[str, ...]:
    refusals = _publish(root)
    assert refusals is not None
    return refusals


def _report(root: Path, user_owned: frozenset[str]) -> str:
    scope = WorkspaceScope(root=str(root), allowed_roots=[str(root)])
    return publication.uncommitted_wiring_report(scope, user_owned)


def test_the_corpus_and_the_guard_rails_it_names_are_one_commit(tmp_git_repo: Path) -> None:
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, "exit 0\n")
    _write(tmp_git_repo, _CONFIG, "strict = true\n")
    _write(tmp_git_repo, "app.txt", "development work\n")

    assert _publish(tmp_git_repo, frozenset({"app.txt"})) == ()

    assert _head(tmp_git_repo)[1] == {_DOC, _SCRIPT, _CONFIG}
    assert list_dirty_paths(tmp_git_repo) == {"app.txt"}


def test_a_round_commits_tracked_files_the_agent_edited_with_the_corpus_and_scripts(
    monkeypatch: pytest.MonkeyPatch, tmp_git_repo: Path
) -> None:
    gate = "ci/gate.txt"
    _write(tmp_git_repo, gate, "run tests\n")
    _write(tmp_git_repo, _CONFIG, "strict = false\n")
    _commit(tmp_git_repo, gate, _CONFIG)
    _write(tmp_git_repo, gate, f"run tests\nrun {_SCRIPT}\n")
    _write(tmp_git_repo, _CONFIG, "strict = true\n")
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, "exit 0\n")
    monkeypatch.setattr(round_landing, "auto_integrate_after_commit", lambda *_a, **_k: None)
    scope = WorkspaceScope(root=str(tmp_git_repo), allowed_roots=[str(tmp_git_repo)])

    landing = round_landing.round_landing(conflict_resolver=None, rebase_stop_resolver=None)

    assert not landing(scope, UnifiedConfig(), frozenset())
    assert _head(tmp_git_repo)[1] == {gate, _CONFIG, _DOC, _SCRIPT}
    assert list_dirty_paths(tmp_git_repo) == frozenset()


def test_wiring_left_with_the_user_is_named_with_what_to_do(tmp_git_repo: Path) -> None:
    gate = "ci/gate.txt"
    _write(tmp_git_repo, _DOC, f"{_COMMAND}RALPH-FACT: lint_config: {_CONFIG}\n")
    _write(tmp_git_repo, _CONFIG, "strict = false\n")
    for path in (gate, "app.txt"):
        _write(tmp_git_repo, path, "old\n")
    _commit(tmp_git_repo, _DOC, _CONFIG, gate, "app.txt")
    _write(tmp_git_repo, _SCRIPT, "exit 0\n")
    _write(tmp_git_repo, gate, f"old\nrun {_SCRIPT}\n")
    _write(tmp_git_repo, _CONFIG, "strict = true\n")
    _write(tmp_git_repo, "app.txt", "development work\n")
    user_owned = frozenset({_SCRIPT, gate, _CONFIG, "app.txt"})

    report = _report(tmp_git_repo, user_owned)

    assert _SCRIPT in report
    assert gate in report
    assert _CONFIG in report
    assert "app.txt" not in report
    assert "not in force" in report
    assert "commit them" in report


def test_readiness_tells_the_operator_which_wiring_is_still_uncommitted(
    monkeypatch: pytest.MonkeyPatch, tmp_git_repo: Path
) -> None:
    gate = "ci/gate.txt"
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, "exit 0\n")
    _write(tmp_git_repo, gate, "old\n")
    _commit(tmp_git_repo, _DOC, _SCRIPT, gate)
    _write(tmp_git_repo, gate, f"run {_SCRIPT}\n")
    emitted: list[str] = []
    monkeypatch.setattr(
        cli_integration,
        "run_policy_readiness_preflight",
        lambda *_args, **_kwargs: ReadinessResult(status=ReadinessStatus.READY, findings=[]),
    )

    cli_integration.run_project_policy_readiness(
        load_result=cli_integration.LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(
                root=str(tmp_git_repo), allowed_roots=[str(tmp_git_repo)]
            ),
            initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="test-uncommitted-wiring",
        ),
        display_context=make_display_context(),
        workspace_factory=MemoryWorkspace,
        emit_factory=emitted.append,
        is_tty=lambda: False,
        catchup_factory=lambda _config, _root: None,
        recover_integration=lambda _scope, _config: None,
        land_readiness_commits=lambda _scope, _config: None,
    )

    assert any(gate in line and "not in force" in line for line in emitted), emitted


def test_unrelated_user_work_gets_no_wiring_report(tmp_git_repo: Path) -> None:
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, "exit 0\n")
    _write(tmp_git_repo, "app.txt", f"already runs {_SCRIPT}\n")
    _commit(tmp_git_repo, _DOC, _SCRIPT, "app.txt")
    _write(tmp_git_repo, "app.txt", f"already runs {_SCRIPT}\nmore\n")

    assert _report(tmp_git_repo, frozenset({"app.txt"})) == ""


def test_a_refused_downgrade_commits_neither_the_corpus_nor_its_guard_rails(
    tmp_git_repo: Path,
) -> None:
    _write(tmp_git_repo, _DOC, _ROW.format("deterministic: make verify"))
    _commit(tmp_git_repo, _DOC)
    before = _head(tmp_git_repo)
    _write(tmp_git_repo, _DOC, _ROW.format("advisory: slow; review: weekly"))
    _write(tmp_git_repo, _SCRIPT, "exit 0\n")

    (reason,) = _refused(tmp_git_repo)

    assert "Run every gate" in reason
    assert _head(tmp_git_repo) == before
    assert list_dirty_paths(tmp_git_repo) == {_DOC, _SCRIPT}


def test_a_guard_the_user_is_rewording_themselves_is_not_judged(tmp_git_repo: Path) -> None:
    _write(tmp_git_repo, _DOC, _ROW.format("deterministic: make verify"))
    _commit(tmp_git_repo, _DOC)
    _write(tmp_git_repo, _DOC, _ROW.format("advisory: slow; review: weekly"))

    assert _publish(tmp_git_repo, frozenset({_DOC})) == ()


@pytest.mark.parametrize(
    ("path", "text", "remedy"),
    [
        (_SCRIPT, f"KEY={_FAKE_KEY}\n", "revert your edit"),
        ("server.pem", "anything\n", "never committed"),
    ],
)
def test_a_file_commit_review_would_reject_as_a_secret_refuses_the_whole_commit(
    tmp_git_repo: Path, path: str, text: str, remedy: str
) -> None:
    before = _head(tmp_git_repo)
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, path, text)

    (reason,) = _refused(tmp_git_repo)

    assert path in reason
    assert _FAKE_KEY not in reason
    assert remedy in reason
    assert _head(tmp_git_repo) == before


def test_a_seed_with_the_documented_example_key_is_committed(tmp_git_repo: Path) -> None:
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, "KEY=AKIAIOSFODNN7EXAMPLE\n")

    assert _publish(tmp_git_repo) == ()
    assert _head(tmp_git_repo)[1] == {_DOC, _SCRIPT}


def test_untracked_files_the_corpus_names_are_reported_and_never_committed(
    tmp_git_repo: Path,
) -> None:
    named = {_SCRIPT, "docs/guide.md", "config/deploy.toml"}
    facts = "".join(f"RALPH-FACT: names: {path}\n" for path in sorted({*named, ".env"}))
    _write(tmp_git_repo, _DOC, facts)
    _commit(tmp_git_repo, _DOC)
    before = _head(tmp_git_repo)
    for path in (*named, ".env"):
        _write(tmp_git_repo, path, "password = 'hunter2'\n")
    user_owned = frozenset({*named, ".env"})

    assert _publish(tmp_git_repo, user_owned) == ()

    assert _head(tmp_git_repo) == before
    report = _report(tmp_git_repo, user_owned)
    assert all(path in report for path in named)
    assert ".env" not in report


def test_guard_rails_landed_without_a_doc_the_user_was_editing_are_reported(
    tmp_git_repo: Path,
) -> None:
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, "exit 0\n")

    assert _publish(tmp_git_repo, frozenset({_DOC})) == ()

    assert _head(tmp_git_repo)[1] == {_SCRIPT}
    report = _report(tmp_git_repo, frozenset({_DOC}))
    assert _DOC in report
    assert "without" in report


def _start(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    invoked: list[str],
    *,
    mode: PolicyMode = PolicyMode.NORMAL,
    on_round: Callable[[], None] | None = None,
    emitted: list[str] | None = None,
) -> None:
    status = ReadinessStatus.REMEDIATION_REQUIRED if on_round else ReadinessStatus.READY
    report: list[str] = [] if emitted is None else emitted

    def _agent_factory(workspace: Workspace) -> InvokePolicyAgent:
        def _agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
            del prompt_path, progress_check
            invoked.append(phase)
            if phase == PHASE_REMEDIATION and on_round is not None:
                on_round()
            elif phase == PHASE_REMEDIATION:
                seed_complete_corpus(workspace)
            return True

        return _agent

    monkeypatch.setattr(
        cli_integration,
        "run_policy_readiness_preflight",
        lambda *_args, **_kwargs: ReadinessResult(status=status, findings=[]),
    )
    cli_integration.run_project_policy_readiness(
        load_result=cli_integration.LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=str(root), allowed_roots=[str(root)]),
            initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="test-policy-start",
        ),
        display_context=make_display_context(),
        mode=mode,
        emit_factory=report.append,
        invoke_remediation_agent_factory=_agent_factory,
        is_tty=lambda: False,
        catchup_factory=lambda _config, _root: None,
        recover_integration=lambda _scope, _config: None,
        land_policy_round=lambda scope, _config, user_owned: finalization.commit_policy_changes(
            scope, user_owned or frozenset()
        ),
        land_readiness_commits=lambda _scope, _config: None,
    )


def _record(root: Path, *paths: str) -> None:
    digests = {path: sha256((root / path).read_bytes()).hexdigest() for path in paths}
    _write(root, markers.POLICY_REMEDIATION_WRITES_REL_PATH, json.dumps(digests))


def test_a_failed_commit_is_told_to_the_operator_and_retried_at_the_next_start(
    monkeypatch: pytest.MonkeyPatch, tmp_git_repo: Path
) -> None:
    def _rejected(*_args: object, **_kwargs: object) -> CommitCreationResult:
        return CommitCreationResult.failed("the ref is not writable")

    before = _head(tmp_git_repo)
    invoked: list[str] = []
    warnings: list[str] = []
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, "exit 0\n")
    _record(tmp_git_repo, _DOC, _SCRIPT)
    sink = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        with monkeypatch.context() as patched:
            patched.setattr(publication, "create_commit", _rejected)
            _start(patched, tmp_git_repo, invoked)
    finally:
        logger.remove(sink)

    assert invoked == []
    assert _head(tmp_git_repo) == before
    assert any("the ref is not writable" in line and "next start" in line for line in warnings), (
        warnings
    )

    _start(monkeypatch, tmp_git_repo, invoked)

    assert invoked == []
    assert _head(tmp_git_repo)[1] == {_DOC, _SCRIPT}


def test_the_operator_is_told_which_files_a_policy_commit_contains(tmp_git_repo: Path) -> None:
    _write(tmp_git_repo, _DOC, _COMMAND)
    for index in range(12):
        _write(tmp_git_repo, f"tools/guard_{index:02}.sh", "exit 0\n")
    lines: list[str] = []
    sink = logger.add(lambda line: lines.append(str(line)), level="INFO", format="{message}")
    try:
        assert _publish(tmp_git_repo) == ()
        assert _publish(tmp_git_repo) == ()
    finally:
        logger.remove(sink)

    (told,) = [line for line in lines if "policy commit" in line]
    assert _head(tmp_git_repo)[0][:9] in told
    assert _DOC in told
    assert "tools/guard_08.sh" in told
    assert "tools/guard_09.sh" not in told
    assert "and 3 more" in told
    assert "your own" in told


def test_a_commit_that_raises_is_a_failure_and_not_a_refusal(
    monkeypatch: pytest.MonkeyPatch, tmp_git_repo: Path
) -> None:
    def _broken(*_args: object, **_kwargs: object) -> CommitCreationResult:
        raise RuntimeError("git is gone")

    monkeypatch.setattr(publication, "create_commit", _broken)
    _write(tmp_git_repo, _DOC, _COMMAND)

    assert _publish(tmp_git_repo) is None


def test_a_file_edited_after_the_agent_staged_it_leaves_nothing_to_commit(
    tmp_git_repo: Path,
) -> None:
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, "exit 1\n")
    _git(tmp_git_repo, "add", _SCRIPT)
    _write(tmp_git_repo, _SCRIPT, "exit 0\n")

    assert _publish(tmp_git_repo) == ()

    assert _head(tmp_git_repo)[1] == {_DOC, _SCRIPT}
    assert list_dirty_paths(tmp_git_repo) == frozenset()


@pytest.mark.parametrize("unstage", [False, True])
def test_a_file_that_equals_the_last_commit_is_never_judged_or_committed(
    tmp_git_repo: Path, unstage: bool
) -> None:
    committed = f"KEY={_FAKE_KEY}\n" if not unstage else "exit 0\n"
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, committed)
    _commit(tmp_git_repo, _DOC, _SCRIPT)
    if unstage:
        _git(tmp_git_repo, "rm", "--cached", "-q", _SCRIPT)
    else:
        _write(tmp_git_repo, _SCRIPT, "older\n")
        _git(tmp_git_repo, "add", _SCRIPT)
        _write(tmp_git_repo, _SCRIPT, committed)
    before = _head(tmp_git_repo)
    warnings: list[str] = []
    sink = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        assert _publish(tmp_git_repo) == ()
    finally:
        logger.remove(sink)

    assert warnings == []
    assert _head(tmp_git_repo) == before


_GATE = "ci/gate.txt"


def _interrupted_round(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    _write(root, _GATE, "run tests\n")
    _commit(root, _GATE)

    def _round() -> None:
        _write(root, _DOC, _COMMAND)
        _write(root, _SCRIPT, "exit 0\n")
        _write(root, _GATE, "run tests\nrun the audits\n")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _start(monkeypatch, root, [], on_round=_round)


def test_an_interrupted_round_lands_whole_at_the_next_start(
    monkeypatch: pytest.MonkeyPatch, tmp_git_repo: Path
) -> None:
    _interrupted_round(monkeypatch, tmp_git_repo)

    _start(monkeypatch, tmp_git_repo, [])

    assert _head(tmp_git_repo)[1] == {_DOC, _SCRIPT, _GATE}


def test_a_file_changed_after_the_interruption_is_the_users_and_is_always_named(
    monkeypatch: pytest.MonkeyPatch, tmp_git_repo: Path
) -> None:
    _interrupted_round(monkeypatch, tmp_git_repo)
    _write(tmp_git_repo, _GATE, "run tests\nthe user's own step\n")

    for _restart in range(2):
        emitted: list[str] = []
        _start(monkeypatch, tmp_git_repo, [], emitted=emitted)

        assert any(_GATE in line and "changed since" in line for line in emitted), emitted
    assert _head(tmp_git_repo)[1] == {_DOC, _SCRIPT}
    assert _GATE in list_dirty_paths(tmp_git_repo)


def test_a_write_is_recorded_while_the_round_still_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_git_repo: Path
) -> None:
    record = tmp_git_repo / markers.POLICY_REMEDIATION_WRITES_REL_PATH
    monkeypatch.setattr(cli_integration, "RECORD_INTERVAL_SECONDS", 0.01)
    seen: list[bool] = []

    def _round() -> None:
        _write(tmp_git_repo, _SCRIPT, "exit 0\n")
        ticks = threading.Event()
        for _attempt in range(80):
            if record.exists() and _SCRIPT in record.read_text(encoding="utf-8"):
                seen.append(True)
                break
            ticks.wait(0.01)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _start(monkeypatch, tmp_git_repo, [], on_round=_round)

    assert seen == [True]


def test_a_version_ralph_already_committed_is_the_users_when_they_restore_it(
    monkeypatch: pytest.MonkeyPatch, tmp_git_repo: Path
) -> None:
    invoked: list[str] = []
    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, "version 1\n")
    _record(tmp_git_repo, _DOC, _SCRIPT)
    _start(monkeypatch, tmp_git_repo, invoked)
    assert _head(tmp_git_repo)[1] == {_DOC, _SCRIPT}
    for path in (_DOC, _SCRIPT):
        _write(tmp_git_repo, path, f"{_COMMAND}version 2\n")
    _commit(tmp_git_repo, _DOC, _SCRIPT)
    development = _head(tmp_git_repo)

    _write(tmp_git_repo, _DOC, _COMMAND)
    _write(tmp_git_repo, _SCRIPT, "version 1\n")
    _start(monkeypatch, tmp_git_repo, invoked)

    assert _head(tmp_git_repo) == development
    assert {_DOC, _SCRIPT} <= list_dirty_paths(tmp_git_repo)


def test_redo_commits_the_files_its_reset_changed(
    monkeypatch: pytest.MonkeyPatch, tmp_git_repo: Path
) -> None:
    obsolete = "docs/ralph-workflow-policy/obsolete-policy.md"
    testing = "TESTING.md"
    _write(tmp_git_repo, obsolete, "old\n")
    _write(
        tmp_git_repo,
        testing,
        f"{markers.MIGRATED_MARKER_TEMPLATE.format(target=_DOC)}\nrun the tests\n",
    )
    _write(tmp_git_repo, "app.txt", "old\n")
    _commit(tmp_git_repo, obsolete, testing, "app.txt")
    _write(tmp_git_repo, "app.txt", "development work\n")

    _start(monkeypatch, tmp_git_repo, [], mode=PolicyMode.REDO)

    left = {path for path in list_dirty_paths(tmp_git_repo) if not path.startswith(".agent/")}
    assert left == {"app.txt"}
    assert not (tmp_git_repo / obsolete).exists()


def test_a_repository_without_a_first_commit_is_not_refused(tmp_path: Path) -> None:
    Repo.init(tmp_path).close()
    _write(tmp_path, _DOC, _COMMAND)

    assert _publish(tmp_path) == ()


def test_the_refusal_report_says_nothing_was_committed_and_why() -> None:
    report = publication.refusal_report(("policy.md: guard: downgraded",))

    assert "NOT committed" in report
    assert "policy.md: guard: downgraded" in report


def test_a_rename_the_user_staged_survives_the_policy_commit(tmp_git_repo: Path) -> None:
    _write(tmp_git_repo, "old.txt", "the user's file\n" * 20)
    _commit(tmp_git_repo, "old.txt")
    with Repo(tmp_git_repo) as repo:
        repo.git.mv("old.txt", "new.txt")
        staged = repo.git.diff("--cached", "--name-status")
        _write(tmp_git_repo, _DOC, _COMMAND)

        assert _publish(tmp_git_repo, frozenset({"old.txt", "new.txt"})) == ()

        assert _head(tmp_git_repo)[1] == {_DOC}
        assert repo.git.diff("--cached", "--name-status") == staged


def test_a_staged_file_with_a_quoted_name_survives_the_policy_commit(tmp_git_repo: Path) -> None:
    name = "r\u00e9sum\u00e9 \u201cdraft\u201d.txt"
    _write(tmp_git_repo, name, "the user's file\n")
    with Repo(tmp_git_repo) as repo:
        repo.git.add(name)
        _write(tmp_git_repo, _DOC, _COMMAND)

        assert _publish(tmp_git_repo, frozenset({name})) == ()

        assert _head(tmp_git_repo)[1] == {_DOC}
        assert repo.git.diff("--cached", "--name-only", "-z").strip("\0") == name


def test_file_names_are_never_read_as_patterns(tmp_git_repo: Path) -> None:
    kept = {":colon.txt", "tools/audit1.sh"}
    guard_rails = {":guard.txt", "tools/audit[1].sh"}
    for path in (*kept, *guard_rails):
        _write(tmp_git_repo, path, "exit 0\n")
    _write(tmp_git_repo, _DOC, _COMMAND)
    with Repo(tmp_git_repo) as repo:
        repo.git.execute(["git", "--literal-pathspecs", "add", *sorted(kept)])

        assert _publish(tmp_git_repo, frozenset(kept)) == ()

        assert _head(tmp_git_repo)[1] == {_DOC, *guard_rails}
        assert set(repo.git.diff("--cached", "--name-only", "-z").strip("\0").split("\0")) == kept
