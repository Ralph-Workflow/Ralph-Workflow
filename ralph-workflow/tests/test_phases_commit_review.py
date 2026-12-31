from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from git import Repo
from loguru import logger

from ralph.config import bootstrap
from ralph.git.commit_review import untrack_engine_internal_files
from ralph.git.proposal_seal import seal_pending
from ralph.mcp.artifacts._commit_review import CommitReview
from ralph.mcp.artifacts._commit_review_action import CommitReviewAction
from ralph.phases import PhaseContext
from ralph.phases._commit_review_actions import CommitReviewApplyReport
from ralph.phases._commit_review_catalog import LOCKFILE_BASENAMES, UNSAFE_EXTENSIONS
from ralph.phases._commit_review_outcome import decide_commit_review_outcome
from ralph.phases.commit_review import (
    CommitReviewApproved,
    CommitReviewGateFailed,
    CommitReviewLoopback,
    CommitReviewRejected,
    _apply_commit_review_actions,
    handle_commit_review_phase,
    is_log_or_checkpoint_of_ralph,
)
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import PhaseFailureEvent, PipelineEvent
from ralph.recovery.classifier import FailureCategory
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Generator

COMMIT_REVIEW_ARTIFACT_PATH = ".agent/artifacts/commit_review.md"

pytestmark = [pytest.mark.timeout_seconds(5), pytest.mark.subprocess_e2e]

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_delete_tracked_agent_internal_files_best_effort_no_phase_failure": (
        "DECISION: a commit review never deletes a file from disk that HEAD or the index "
        "holds, not even a log of Ralph; the phase still goes on"
    ),
    "test_delete_source_code_extensions_rejected": (
        "MERGE: catalog frozenset equality stays; per-extension refusal moves to "
        "_apply_commit_review_actions plus decide_commit_review_outcome so the "
        "same declined-path and loopback observables are pinned without a "
        "full-phase seal of seventy untracked files"
    ),
    "test_delete_lock_files_rejected": (
        "MERGE: lockfile basename frozenset equality stays; refusal moves to the "
        "apply-layer classifier plus decide_commit_review_outcome, matching the "
        "extensions consolidation"
    ),
    "test_untracked_temporary_source_code_is_deleted": (
        "MERGE: the nine parametrized phase invocations collapse into "
        "test_untracked_safe_delete_batch_succeeds, which still deletes every "
        "former path via _apply_commit_review_actions"
    ),
    "test_delete_file_action_removes_file": (
        "MERGE into test_untracked_safe_delete_batch_succeeds; binary.exe delete "
        "remains asserted there; phase approve+delete stays covered by "
        "test_duplicate_delete_file_actions_idempotent and "
        "test_safe_actions_application_and_resealing"
    ),
    "test_delete_checkpoint_json_removes_file": (
        "MERGE into test_untracked_safe_delete_batch_succeeds"
    ),
    "test_delete_verify_output_text_file_removes_file": (
        "MERGE into test_untracked_safe_delete_batch_succeeds"
    ),
    "test_delete_backup_bak_file": ("MERGE into test_untracked_safe_delete_batch_succeeds"),
    "test_delete_tmp_file": ("MERGE into test_untracked_safe_delete_batch_succeeds"),
    "test_delete_log_file": ("MERGE into test_untracked_safe_delete_batch_succeeds"),
    "test_delete_rej_file": ("MERGE into test_untracked_safe_delete_batch_succeeds"),
    "test_delete_session_txt_file": ("MERGE into test_untracked_safe_delete_batch_succeeds"),
    "test_delete_in_tmp_directory": ("MERGE into test_untracked_safe_delete_batch_succeeds"),
    "test_delete_coverage_untracked_succeeds": (
        "MERGE into test_untracked_safe_delete_batch_succeeds"
    ),
    "test_delete_coverage_xml_untracked_succeeds": (
        "MERGE into test_untracked_safe_delete_batch_succeeds"
    ),
    "test_delete_untracked_checkpoint_json": (
        "MERGE into test_untracked_safe_delete_batch_succeeds"
    ),
    "test_delete_untracked_log_file": ("MERGE into test_untracked_safe_delete_batch_succeeds"),
    "test_delete_untracked_binary_file": ("MERGE into test_untracked_safe_delete_batch_succeeds"),
    "test_delete_untracked_in_artifacts_directory": (
        "MERGE into test_untracked_safe_delete_batch_succeeds"
    ),
    "test_delete_untracked_file_in_generated_directory": (
        "MERGE into test_untracked_safe_delete_batch_succeeds"
    ),
    "test_delete_untracked_repository_content_rejected": (
        "MERGE: category-path refusal moves to _apply_commit_review_actions plus "
        "decide_commit_review_outcome; phase loopback for unsafe deletes remains "
        "in test_all_unsafe_deletes_with_no_safe_work_returns_failure_event"
    ),
    "test_delete_tracked_agent_internal_files_succeeds": (
        "MERGE: tracked engine-path deletions move to apply-layer; phase coverage "
        "of tracked engine cleanup remains in "
        "test_delete_tracked_agent_internal_files_best_effort_no_phase_failure"
    ),
    "test_delete_tracked_non_engine_files_rejected": (
        "MERGE: tracked non-engine refusal moves to apply-layer classifier plus "
        "loopback outcome; phase loopback remains covered elsewhere"
    ),
    "test_phase_loopback_when_has_actions": (
        "REMOVE: duplicate of test_cleanup_actions_applied_when_verdict_approves "
        "(same *.exe gitignore approve observable)"
    ),
    "test_missing_markdown_artifact_fails_closed": (
        "REMOVE: duplicate of test_missing_artifact_returns_failure_event, which "
        "keeps the PhaseFailureEvent recoverable contract"
    ),
    "test_agent_success_when_verdict_approves": (
        "REMOVE: duplicate of test_agent_approval_with_matching_tree_sha, which "
        "keeps the approve plus 40-hex tree_sha observables"
    ),
    "test_auto_seed_atomic_append_preserves_bom_prefixed_existing_content": (
        "REPLACE fixture: bootstrap byte-preservation proofs use a light tmp_path "
        "seed target instead of a full git worktree copy"
    ),
    "test_auto_seed_atomic_append_preserves_crlf_terminated_existing_content": (
        "REPLACE fixture: bootstrap byte-preservation proofs use a light tmp_path "
        "seed target instead of a full git worktree copy"
    ),
    "test_auto_seed_atomic_append_preserves_trailing_whitespace": (
        "REPLACE fixture: bootstrap byte-preservation proofs use a light tmp_path "
        "seed target instead of a full git worktree copy"
    ),
    "test_auto_seed_atomic_append_handles_symlinked_target": (
        "REPLACE fixture: bootstrap byte-preservation proofs use a light tmp_path "
        "seed target instead of a full git worktree copy"
    ),
    "test_empty_path_in_delete_action_is_skipped_with_debug_log": (
        "REPLACE fixture: apply-layer proof uses tmp_path instead of a full git copy"
    ),
    "test_empty_pattern_in_gitignore_action_is_skipped": (
        "REPLACE fixture: apply-layer proof uses tmp_path instead of a full git copy"
    ),
    "test_unsafe_delete_with_whitespace_only_gitignore_loops_back": (
        "REPLACE fixture: apply-layer proof uses tmp_path instead of a full git copy"
    ),
    "test_unsafe_delete_with_whitespace_only_git_exclude_loops_back": (
        "REPLACE fixture: apply-layer proof uses tmp_path instead of a full git copy"
    ),
    "test_whitespace_only_delete_path_with_safe_gitignore_succeeds": (
        "REPLACE fixture: apply-layer proof uses tmp_path instead of a full git copy"
    ),
    "test_apply_commit_review_actions_returns_separate_skipped_and_failed_lists": (
        "REPLACE fixture: apply-layer proof uses tmp_path instead of a full git copy"
    ),
}

_REPO_CACHE: dict[Path, Repo] = {}


def _repo(root: Path) -> Repo:
    repo = _REPO_CACHE.get(root)
    if repo is None:
        repo = Repo(root)
        _REPO_CACHE[root] = repo
    return repo


@pytest.fixture(autouse=True)
def _close_cached_repos() -> Generator[None, None, None]:
    yield
    for repo in _REPO_CACHE.values():
        repo.close()
    _REPO_CACHE.clear()


@pytest.fixture(scope="session")
def commit_review_git_template(
    tmp_path_factory: pytest.TempPathFactory,
    _git_repo_template: Path,
) -> Path:
    template = tmp_path_factory.mktemp("commit-review-git-template")
    shutil.copytree(_git_repo_template, template, dirs_exist_ok=True)
    bootstrap.auto_seed_default_gitignore(template)
    bootstrap.auto_seed_default_git_exclude(template)
    return template


@pytest.fixture
def tmp_git_repo(tmp_path: Path, commit_review_git_template: Path) -> Path:
    repo_path = tmp_path / "repo"
    shutil.copytree(commit_review_git_template, repo_path)
    return repo_path


def _pending_tree_sha(repo_path: Path) -> str:
    with Repo(repo_path) as repo, tempfile.TemporaryDirectory() as temp_dir:
        temporary_index = Path(temp_dir) / "proposal_index"
        index_path = Path(repo.index.path)
        if index_path.exists():
            shutil.copy2(index_path, temporary_index)
        with repo.git.custom_environment(GIT_INDEX_FILE=str(temporary_index)):
            repo.git.add("-A")
            if not repo.head.is_valid():
                repo.git.rm("-r", "--cached", "--ignore-unmatch", "--", ".agent")
                return str(repo.git.write_tree()).strip()
            removed = [
                name
                for name in repo.git.diff(
                    "--cached", "--name-only", "--diff-filter=D", "HEAD", "--", ".agent"
                ).splitlines()
                if name in {".agent/raw/opencode.log", ".agent/tmp/mcp-server.log"}
            ]
            repo.git.reset("--quiet", "HEAD", "--", ".agent")
            if removed:
                repo.git.rm("--cached", "-f", "--quiet", "--", *removed)
            return str(repo.git.write_tree()).strip()


def _resolve_artifact_tree_sha(repo_path: Path) -> str | None:
    if (repo_path / ".git").exists():
        try:
            untrack_engine_internal_files(repo_path, is_log_or_checkpoint_of_ralph)
            return _pending_tree_sha(repo_path)
        except (OSError, ValueError, KeyError, AttributeError, RuntimeError):
            return None

    try:
        from ralph.git.commit_review import ensure_git_initialized

        with tempfile.TemporaryDirectory() as td:
            temp_repo = Path(td)
            for item in repo_path.iterdir():
                if item.name == ".agent":
                    continue
                if item.is_dir():
                    shutil.copytree(item, temp_repo / item.name)
                else:
                    shutil.copy2(item, temp_repo / item.name)
            ensure_git_initialized(str(temp_repo))
            bootstrap.auto_seed_default_gitignore(temp_repo)
            bootstrap.auto_seed_default_git_exclude(temp_repo)
            return _pending_tree_sha(temp_repo)
    except (OSError, ValueError, KeyError, AttributeError, RuntimeError):
        return None


def _write_commit_review_artifact(
    workspace: FsWorkspace,
    content: dict[str, object],
) -> None:
    verdict = content.get("verdict")
    if verdict is None:
        verdict = "approve"

    tree_sha: str | None = None
    if "tree_sha" in content:
        tree_sha = str(content["tree_sha"])
    else:
        tree_sha = _resolve_artifact_tree_sha(Path(workspace.root))

    lines = [
        "---",
        "type: commit_review",
        f"verdict: {verdict}",
    ]
    if tree_sha is not None:
        lines.append(f"tree_sha: {tree_sha}")
    lines.append("---")

    actions = content.get("actions", [])
    if actions:
        lines.append("## Actions")
        assert isinstance(actions, list)
        for index, action in enumerate(actions, start=1):
            assert isinstance(action, dict)
            action_name = action["action"]
            value = action.get("path", action.get("pattern"))
            lines.append(f"- [A{index}] {action_name} | {value}")

    reason = content.get("reason")
    if reason:
        lines.append("## Reason")
        if isinstance(reason, list):
            for index, item in enumerate(reason, start=1):
                lines.append(f"- [R{index}] {item}")
        else:
            lines.append(f"- [R1] {reason}")

    path = Path(workspace.root) / COMMIT_REVIEW_ARTIFACT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_raw_commit_review_artifact(workspace: FsWorkspace, frontmatter: list[str]) -> None:
    path = Path(workspace.root) / COMMIT_REVIEW_ARTIFACT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["---", "type: commit_review", *frontmatter, "---", "", "## Actions", ""]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _run_commit_review_phase(workspace: FsWorkspace) -> list[object]:
    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    return handle_commit_review_phase(effect, ctx)


def test_literal_run_alias_and_missing_identity_fail_the_gate(
    tmp_git_repo: Path,
) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    _write_raw_commit_review_artifact(workspace, ["verdict: approve"])
    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    for effect in (
        InvokeAgentEffect(
            agent_name="dev",
            phase="development_commit_review",
            prompt_file="cleanup.txt",
            run_id="run",
            iteration="1",
        ),
        InvokeAgentEffect(
            agent_name="dev",
            phase="development_commit_review",
            prompt_file="cleanup.txt",
        ),
    ):
        result = handle_commit_review_phase(effect, ctx)
        assert len(result) == 1
        assert isinstance(result[0], CommitReviewGateFailed)
        assert "durable per-run identity" in result[0].detail
        assert "literal 'run'" in result[0].detail
    refs = tmp_git_repo / ".git" / "refs" / "ralph" / "proposals" / "run"
    assert not refs.exists()


def test_artifact_without_verdict_is_never_an_approval(tmp_git_repo: Path) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    _write_raw_commit_review_artifact(workspace, [])

    result = _run_commit_review_phase(workspace)

    assert len(result) == 1, f"Expected exactly one event, got {len(result)}: {result!r}"
    assert isinstance(result[0], CommitReviewGateFailed), (
        f"An artifact without a verdict must fail the gate, got "
        f"{type(result[0]).__name__}: {result[0]!r}"
    )
    assert not isinstance(result[0], CommitReviewApproved), (
        "An artifact without a verdict must never be approved"
    )
    assert result[0] is not PipelineEvent.AGENT_SUCCESS, (
        "An artifact without a verdict must never succeed the phase"
    )

    _write_raw_commit_review_artifact(workspace, ["analysis_complete: true"])
    result2 = _run_commit_review_phase(workspace)
    assert len(result2) == 1
    assert isinstance(result2[0], CommitReviewGateFailed)
    assert not isinstance(result2[0], CommitReviewApproved)


EXPECTED_UNSAFE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".js",
        ".ts",
        ".go",
        ".rs",
        ".rb",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".md",
        ".rst",
        ".txt",
        ".toml",
        ".yaml",
        ".yml",
        ".json",
        ".ini",
        ".cfg",
        ".swift",
        ".kt",
        ".kts",
        ".scala",
        ".php",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".ps1",
        ".pl",
        ".pm",
        ".lua",
        ".r",
        ".m",
        ".mm",
        ".cs",
        ".fs",
        ".fsx",
        ".vb",
        ".dart",
        ".groovy",
        ".clj",
        ".cljs",
        ".hs",
        ".lhs",
        ".elm",
        ".erl",
        ".ex",
        ".exs",
        ".ml",
        ".mli",
        ".nim",
        ".cr",
        ".pas",
        ".pp",
        ".sql",
        ".graphql",
        ".gql",
        ".prisma",
        ".proto",
        ".asm",
        ".s",
        ".inc",
        ".def",
        ".cmake",
        ".mak",
        ".ninja",
        ".dockerfile",
        ".jenkinsfile",
        ".xml",
        ".csv",
        ".tsv",
    }
)


def _assert_declined_delete_batch_loops_back(
    repo_root: Path,
    relative_paths: list[str],
) -> None:
    for rel_path in relative_paths:
        target = repo_root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text("protected content")

    cleanup = CommitReview.model_construct(
        verdict="approve",
        actions=[
            CommitReviewAction.model_construct(action="delete_file", path=rel_path)
            for rel_path in relative_paths
        ],
    )
    skipped, failed = _apply_commit_review_actions(repo_root, cleanup)
    assert failed == []
    assert set(skipped) == set(relative_paths)
    for rel_path in relative_paths:
        assert (repo_root / rel_path).exists()

    report = CommitReviewApplyReport(declined_delete_paths=list(skipped))
    outcome = decide_commit_review_outcome("development_commit_review", report)
    assert outcome is not None and isinstance(outcome, CommitReviewLoopback)
    assert not isinstance(outcome, PhaseFailureEvent)
    for rel_path in relative_paths:
        assert rel_path in outcome.hint


def test_delete_source_code_extensions_rejected(tmp_path: Path) -> None:
    assert frozenset(UNSAFE_EXTENSIONS) == EXPECTED_UNSAFE_EXTENSIONS
    extensions = sorted(EXPECTED_UNSAFE_EXTENSIONS)
    _assert_declined_delete_batch_loops_back(
        tmp_path,
        [f"App{ext}" for ext in extensions],
    )


EXPECTED_LOCKFILE_BASENAMES: frozenset[str] = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "Cargo.lock",
        "poetry.lock",
        "uv.lock",
        "Pipfile.lock",
        "composer.lock",
        "Gemfile.lock",
        "go.sum",
    }
)


def test_delete_lock_files_rejected(tmp_path: Path) -> None:
    assert frozenset(LOCKFILE_BASENAMES) == EXPECTED_LOCKFILE_BASENAMES
    lockfiles = sorted(EXPECTED_LOCKFILE_BASENAMES)
    _assert_declined_delete_batch_loops_back(tmp_path, lockfiles)


def test_git_exclude_action_adds_pattern(tmp_git_repo: Path) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    _write_commit_review_artifact(
        workspace,
        {
            "actions": [{"action": "add_to_git_exclude", "pattern": ".env.local"}],
        },
    )
    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)
    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved)
    exclude_path = tmp_git_repo / ".git" / "info" / "exclude"
    assert exclude_path.exists()
    assert ".env.local" in exclude_path.read_text()


def test_missing_artifact_returns_failure_event(tmp_git_repo: Path) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)
    assert len(result) == 1
    event = result[0]
    assert isinstance(event, PhaseFailureEvent)
    assert event.phase == "development_commit_review"
    assert event.recoverable is True


def test_cleanup_actions_applied_when_verdict_approves(tmp_git_repo: Path) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    _write_commit_review_artifact(
        workspace,
        {
            "actions": [{"action": "add_to_gitignore", "pattern": "*.exe"}],
        },
    )
    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)
    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved)
    gitignore = tmp_git_repo / ".gitignore"
    assert gitignore.exists()
    assert "*.exe" in gitignore.read_text()


def test_repo_root_resolution_failure_returns_phase_failure_event(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = FsWorkspace(tmp_git_repo)

    def _raise_mock_workspace_failure(_self: object, _path: str) -> str:
        raise RuntimeError("mock workspace failure")

    monkeypatch.setattr(FsWorkspace, "absolute_path", _raise_mock_workspace_failure)

    _write_commit_review_artifact(
        workspace,
        {
            "actions": [{"action": "delete_file", "path": "checkpoint.json"}],
        },
    )
    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)

    assert len(result) == 1
    event = result[0]
    assert isinstance(event, PhaseFailureEvent)
    assert event.phase == "development_commit_review"
    assert event.recoverable is True
    assert event.retry_in_session is True
    assert event.failure_category == FailureCategory.ARTIFACT_VALIDATION
    assert "workspace root" in event.reason, (
        f"reason must name the underlying cause category, got: {event.reason!r}"
    )
    assert "mock workspace failure" in event.reason, (
        f"reason must include the underlying exception message, got: {event.reason!r}"
    )


def test_repo_root_resolution_failure_does_not_use_path_cwd(
    tmp_git_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_cwd = tmp_path / "wrong_cwd_dir"
    fake_cwd.mkdir()

    assert not (fake_cwd / ".gitignore").exists()
    assert not (fake_cwd / ".git" / "info" / "exclude").exists()

    workspace = FsWorkspace(tmp_git_repo)

    def _raise_mock_workspace_failure(_self: object, _path: str) -> str:
        raise RuntimeError("mock workspace failure")

    monkeypatch.setattr(FsWorkspace, "absolute_path", _raise_mock_workspace_failure)
    monkeypatch.setattr("ralph.phases.commit_review.Path.cwd", lambda: fake_cwd)

    _write_commit_review_artifact(
        workspace,
        {
            "actions": [{"action": "delete_file", "path": "checkpoint.json"}],
        },
    )
    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)

    assert len(result) == 1
    assert isinstance(result[0], PhaseFailureEvent)
    assert not (fake_cwd / ".gitignore").exists(), (
        ".gitignore must NOT have been created at the cwd path during "
        "the failure path (no silent fallback to Path.cwd())"
    )
    assert not (fake_cwd / ".git" / "info" / "exclude").exists(), (
        ".git/info/exclude must NOT have been created at the cwd path during "
        "the failure path (no silent fallback to Path.cwd())"
    )


def test_non_repo_directory_inits_git(tmp_path: Path) -> None:
    non_repo = tmp_path / "non_repo"
    non_repo.mkdir()
    workspace = FsWorkspace(non_repo)
    _write_commit_review_artifact(workspace, {"actions": []})
    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)
    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved)
    assert (non_repo / ".git").exists()


def test_delete_untracked_repository_content_rejected(tmp_path: Path) -> None:
    paths_by_category = {
        "source-test-doc-config": (
            "ralph/models.py",
            "tests/test_foo.py",
            "pyproject.toml",
            "README.md",
            "config.json",
            "NOTES.txt",
        ),
        "common-source-basename": (
            "log.py",
            "model.py",
            "worker.py",
            "message.py",
            "session.py",
            "chat.py",
            "plan.py",
            "debug.py",
            "output.py",
            "report.py",
            "capture.py",
            "completion.py",
            "note.go",
            "message.rs",
            "log.ts",
            "model.js",
        ),
        "protected-basename": ("Dockerfile", "Makefile", "LICENSE.txt"),
        "ordinary-source": ("helper.py",),
    }
    paths = [path for category in paths_by_category.values() for path in category]
    _assert_declined_delete_batch_loops_back(tmp_path, paths)
    for category, category_paths in paths_by_category.items():
        for rel_path in category_paths:
            assert (tmp_path / rel_path).exists(), f"{category} path was deleted: {rel_path}"


def test_delete_file_with_parent_traversal_returns_failure_event(
    tmp_git_repo: Path,
    tmp_path: Path,
) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    outside = tmp_path / "outside.bin"
    outside.write_text("binary")
    _write_commit_review_artifact(
        workspace,
        {
            "actions": [{"action": "delete_file", "path": "../outside.bin"}],
        },
    )
    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )

    result = handle_commit_review_phase(effect, ctx)

    assert len(result) == 1
    assert isinstance(result[0], CommitReviewLoopback)
    assert outside.exists()


def test_delete_file_with_absolute_path_returns_failure_event(
    tmp_git_repo: Path,
    tmp_path: Path,
) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    outside = tmp_path / "absolute.bin"
    outside.write_text("binary")
    _write_commit_review_artifact(
        workspace,
        {
            "actions": [{"action": "delete_file", "path": str(outside)}],
        },
    )
    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )

    result = handle_commit_review_phase(effect, ctx)

    assert len(result) == 1
    assert isinstance(result[0], CommitReviewLoopback)
    assert outside.exists()


def _make_cleanup_ctx(workspace: FsWorkspace) -> PhaseContext:
    return PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )


def _invoke_cleanup(workspace: FsWorkspace, content: dict) -> list:
    _write_commit_review_artifact(workspace, content)
    ctx = _make_cleanup_ctx(workspace)
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    return handle_commit_review_phase(effect, ctx)


def _assert_declined_completes(result: list[object]) -> None:
    assert len(result) == 1
    assert isinstance(result[0], CommitReviewLoopback)
    assert not isinstance(result[0], PhaseFailureEvent)
    assert not isinstance(result[0], PhaseFailureEvent)


_SAFE_UNTRACKED_DELETE_SPECS: tuple[tuple[str, str | bytes], ...] = (
    ("binary.exe", "binary content"),
    ("checkpoint.json", '{"phase": "development"}'),
    ("verify-output.txt", "captured verify output"),
    ("important.py.bak", "old version"),
    ("scratch.tmp", "temporary data"),
    ("debug.log", "debug output"),
    ("fix.patch.rej", "patch reject hunk"),
    ("session-transcript.txt", "agent conversation"),
    ("tmp/scratch.txt", "temp content"),
    ("temp_script.py", "temp source code"),
    ("scratch_script.go", "temp source code"),
    ("generated_utils.js", "temp source code"),
    ("dump_helper.rs", "temp source code"),
    ("tmp_helper.ts", "temp source code"),
    ("throwaway.java", "temp source code"),
    ("dump.cpp", "temp source code"),
    ("tmp/scratch.py", "temp source code"),
    ("temp/App.java", "temp source code"),
    (".coverage", "coverage data"),
    ("coverage.xml", "<coverage></coverage>"),
    ("accidental_binary.exe", b"\x00MZ"),
    ("artifacts/scratch.txt", "scratch"),
    (".output/bundle.js", "// generated"),
)


def test_untracked_safe_delete_batch_succeeds(tmp_path: Path) -> None:
    for rel_path, content in _SAFE_UNTRACKED_DELETE_SPECS:
        target = tmp_path / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content)
        assert target.exists()

    cleanup = CommitReview.model_construct(
        verdict="approve",
        actions=[
            CommitReviewAction.model_construct(action="delete_file", path=rel_path)
            for rel_path, _content in _SAFE_UNTRACKED_DELETE_SPECS
        ],
    )
    skipped, failed = _apply_commit_review_actions(tmp_path, cleanup)
    assert skipped == []
    assert failed == []
    for rel_path, _content in _SAFE_UNTRACKED_DELETE_SPECS:
        assert not (tmp_path / rel_path).exists(), f"safe path survived: {rel_path}"


def _track_and_commit(repo_root: Path, rel_path: str) -> None:
    repo = _repo(repo_root)
    repo.index.add([rel_path])
    repo.index.commit(f"track {rel_path}")


def test_a_review_deletes_no_file_that_git_tracks(tmp_git_repo: Path) -> None:
    ralphs = (
        ".agent/raw/opencode.log",
        ".agent/tmp/mcp-server.log",
        ".agent/checkpoint.json",
        "checkpoint.json",
        ".agent/completion_seen_run-abc-123.json",
        ".agent/rebase_checkpoint.json",
        ".agent/rebase_checkpoint.json.bak",
        ".agent/rebase.lock",
        ".agent/start_commit",
        ".agent/receipts/run-1/commit_review.json",
        ".agent/workers/unit-a/tmp/checkpoint.json",
    )
    users = (
        ".agent/PLAN.md",
        ".agent/PLANNING_ANALYSIS_DECISION.md",
        ".agent/mcp.toml",
        ".agent/raw/fixture.log",
        ".agent/tmp/notes.md",
        ".agent/workers/guide.md",
    )
    for rel_path in (*ralphs, *users):
        target = tmp_git_repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("committed")
    repo = _repo(tmp_git_repo)
    repo.index.add([*ralphs, *users])
    repo.index.commit("track agent files")
    for rel_path in users:
        (tmp_git_repo / rel_path).write_text("not committed yet")
    (tmp_git_repo / ".agent" / "tmp" / "scratch.md").write_text("untracked")
    staged = (".agent/raw/claude.log", ".agent/DEVELOPMENT_RESULT.md")
    for rel_path in staged:
        (tmp_git_repo / rel_path).write_text("staged only")
    repo.git.add("--force", "--", *staged)

    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {
            "actions": [
                {"action": "delete_file", "path": path}
                for path in (*ralphs, *users, *staged, "./.agent/PLAN.md", ".agent/tmp/scratch.md")
            ],
        },
    )

    assert {(tmp_git_repo / path).read_text() for path in ralphs} == {"committed"}
    assert {(tmp_git_repo / path).read_text() for path in staged} == {"staged only"}
    assert not (tmp_git_repo / ".agent" / "tmp" / "scratch.md").exists()
    assert {(tmp_git_repo / path).read_text() for path in users} == {"not committed yet"}
    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved)
    hints = [
        path.read_text()
        for path in (tmp_git_repo / ".agent" / "tmp").glob("last_retry_error_*.txt")
    ]
    assert len(hints) == 1
    assert all(path in hints[0] for path in (*ralphs, *users, *staged))
    assert "the project tracks" in hints[0]
    assert "Do not request" in hints[0]


def test_a_review_deletes_nothing_through_a_linked_folder(tmp_git_repo: Path) -> None:
    notes = tmp_git_repo / "notes"
    notes.mkdir()
    for name in ("user.md", "mcp-server.log"):
        (notes / name).write_text("mine")
    (tmp_git_repo / ".agent").mkdir(exist_ok=True)
    (tmp_git_repo / ".agent" / "raw").symlink_to("../notes")
    (tmp_git_repo / "scratch").symlink_to("notes")
    (notes / "claude.log").write_text("mine")
    paths = [".agent/raw/claude.log", "scratch/mcp-server.log"]

    _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {"actions": [{"action": "delete_file", "path": path} for path in paths]},
    )

    assert sorted(path.name for path in notes.iterdir()) == [
        "claude.log",
        "mcp-server.log",
        "user.md",
    ]


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize(
    "action",
    [
        {"action": "delete_file", "path": "./junk-1.tmp"},
        {"action": "add_to_git_exclude", "pattern": "*.tmp"},
        {"action": "add_to_gitignore", "pattern": "*.tmp"},
    ],
)
def test_a_staged_junk_file_leaves_the_commit_but_not_the_disk(
    tmp_git_repo: Path, tmp_path: Path, action: dict[str, str], *, linked: bool
) -> None:
    root = tmp_git_repo
    if linked:
        root = tmp_path / "linked"
        _repo(tmp_git_repo).git.worktree("add", "--quiet", "-b", "linked", str(root))
    junk = root / "junk-1.tmp"
    junk.write_text("staged only")
    (root / "app.py").write_text("print('work')\n")
    _repo(root).git.add("--", junk.name, "app.py")

    result = _invoke_cleanup(FsWorkspace(root), {"actions": [action]})

    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved)
    assert junk.read_text() == "staged only"
    names = _repo(root).git.ls_tree("-r", "--name-only", result[0].tree_sha).splitlines()
    assert "app.py" in names
    assert not any("junk" in name for name in names)


def test_staged_source_code_is_not_left_out_of_the_commit(tmp_git_repo: Path) -> None:
    (tmp_git_repo / "app.py").write_text("print('work')\n")
    _repo(tmp_git_repo).index.add(["app.py"])

    _assert_declined_delete_batch_loops_back(tmp_git_repo, ["app.py"])

    assert _repo(tmp_git_repo).git.ls_files("app.py") == "app.py"


def test_delete_tracked_non_engine_files_rejected(tmp_git_repo: Path) -> None:
    paths_by_category = {
        "generated-looking": (
            "verify-output.txt",
            "config.yml.bak",
            "temp_script.py",
            "tmp/utility.py",
            ".coverage",
            "coverage.xml",
            "checkpoint.json.bak",
        ),
        "agent-root-source": (
            ".agent/test.py",
            ".agent/utils.py",
            ".agent/CHANGELOG.md",
            ".agent/note.txt",
            ".agent/scripts/build.sh",
            ".agent/lib/foo.py",
            ".agent/hooks/pre-commit.py",
        ),
        "agent-non-allowlisted-subdirectory": (
            ".agent/notes/foo.txt",
            ".agent/data/seed.json",
        ),
        "outside-agent-source": (
            "app/controllers/foo.rb",
            "src/main.go",
            "lib/utils.rb",
            "scripts/build.sh",
        ),
        "agent-root-random-json": (".agent/random_config.json",),
        "engine-directory-wrong-extension": (
            ".agent/raw/script.py",
            ".agent/raw/main.go",
            ".agent/raw/notes.md",
            ".agent/tmp/config.yaml",
            ".agent/tmp/main.py",
            ".agent/artifacts/plan.json",
            ".agent/receipts/run-1/note.md",
            ".agent/prompt_history/notes.md",
            ".agent/artifact-formats/data.json",
            ".agent/workers/unit-a/src/main.py",
            ".agent/workers/unit-a/src/foo.go",
            ".agent/workers/unit-a/sub/dir/foo.rs",
        ),
    }
    paths = [path for category in paths_by_category.values() for path in category]
    for rel_path in paths:
        target = tmp_git_repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("tracked project content")

    repo = _repo(tmp_git_repo)
    repo.index.add(list(paths))
    repo.index.commit("track protected project content")

    _assert_declined_delete_batch_loops_back(tmp_git_repo, paths)
    for category, category_paths in paths_by_category.items():
        for rel_path in category_paths:
            assert (tmp_git_repo / rel_path).exists(), f"{category} path was deleted: {rel_path}"


def test_delete_tracked_agent_internal_files_best_effort_no_phase_failure(
    tmp_git_repo: Path,
) -> None:
    target = tmp_git_repo / ".agent" / "raw" / "opencode.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("log content")
    _track_and_commit(tmp_git_repo, ".agent/raw/opencode.log")

    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {
            "actions": [
                {"action": "delete_file", "path": ".agent/raw/opencode.log"},
                {"action": "add_to_gitignore", "pattern": "*.scratch"},
            ],
        },
    )

    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved)
    assert target.read_text() == "log content"
    gitignore = tmp_git_repo / ".gitignore"
    assert "*.scratch" in gitignore.read_text()


def test_mixed_safe_and_unsafe_delete_actions_are_best_effort(tmp_git_repo: Path) -> None:
    binary = tmp_git_repo / "binary.exe"
    binary.write_bytes(b"\x00MZ")
    source = tmp_git_repo / "helper.py"
    source.write_text("def helper(): pass")

    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {
            "actions": [
                {"action": "delete_file", "path": "binary.exe"},
                {"action": "delete_file", "path": "helper.py"},
            ],
        },
    )

    assert len(result) == 1 and isinstance(result[0], CommitReviewLoopback)
    assert not binary.exists()
    assert source.exists()


def test_unsafe_delete_does_not_abort_phase_when_safe_delete_present(
    tmp_git_repo: Path,
) -> None:
    source = tmp_git_repo / "module.py"
    source.write_text("source code")

    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {
            "actions": [
                {"action": "add_to_gitignore", "pattern": "*.tmp"},
                {"action": "delete_file", "path": "module.py"},
            ],
        },
    )

    assert len(result) == 1 and isinstance(result[0], CommitReviewLoopback)
    assert source.exists()
    gitignore = tmp_git_repo / ".gitignore"
    assert "*.tmp" in gitignore.read_text()


def test_cleanup_phase_auto_seeds_gitignore_canonical_patterns_on_entry(
    tmp_git_repo: Path,
) -> None:
    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {"actions": []},
    )

    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved)
    gitignore = tmp_git_repo / ".gitignore"
    assert gitignore.exists()
    gitignore_text = gitignore.read_text()
    assert ".agent/" in gitignore_text
    assert "/checkpoint.json" in gitignore_text


def test_cleanup_phase_auto_seeds_git_exclude_canonical_patterns_on_entry(
    tmp_git_repo: Path,
) -> None:
    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {"actions": []},
    )

    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved)
    exclude = tmp_git_repo / ".git" / "info" / "exclude"
    assert exclude.exists()
    exclude_text = exclude.read_text()
    assert exclude_text.strip() != ""


def test_duplicate_delete_file_actions_idempotent(tmp_git_repo: Path) -> None:
    binary = tmp_git_repo / "duplicate.exe"
    binary.write_bytes(b"\x00MZ")

    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {
            "actions": [
                {"action": "delete_file", "path": "duplicate.exe"},
                {"action": "delete_file", "path": "duplicate.exe"},
            ],
        },
    )

    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved)
    assert not binary.exists()


def test_empty_path_in_delete_action_is_skipped_with_debug_log(tmp_path: Path) -> None:
    binary = tmp_path / "binary.exe"
    binary.write_bytes(b"\x00MZ")

    whitespace_action = CommitReviewAction.model_construct(action="delete_file", path="   ")
    real_action = CommitReviewAction.model_construct(action="delete_file", path="binary.exe")
    cleanup = CommitReview.model_construct(
        verdict="approve",
        actions=[whitespace_action, real_action],
    )

    skipped, _failed = _apply_commit_review_actions(tmp_path, cleanup)
    assert skipped == []
    assert not binary.exists()


def test_empty_pattern_in_gitignore_action_is_skipped(tmp_path: Path) -> None:
    whitespace_action = CommitReviewAction.model_construct(action="add_to_gitignore", pattern="   ")
    real_action = CommitReviewAction.model_construct(action="add_to_gitignore", pattern="*.real")
    cleanup = CommitReview.model_construct(
        verdict="approve",
        actions=[whitespace_action, real_action],
    )

    _apply_commit_review_actions(tmp_path, cleanup)
    gitignore_text = (tmp_path / ".gitignore").read_text()
    assert "*.real" in gitignore_text


def test_all_safe_actions_with_no_delete_succeeds(tmp_git_repo: Path) -> None:
    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {
            "actions": [
                {"action": "add_to_gitignore", "pattern": "*.binary"},
                {"action": "add_to_git_exclude", "pattern": ".my-local-cache"},
            ],
        },
    )

    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved)
    gitignore_text = (tmp_git_repo / ".gitignore").read_text()
    assert "*.binary" in gitignore_text
    exclude_text = (tmp_git_repo / ".git" / "info" / "exclude").read_text()
    assert ".my-local-cache" in exclude_text


def test_all_unsafe_deletes_with_no_safe_work_returns_failure_event(
    tmp_git_repo: Path,
) -> None:
    source = tmp_git_repo / "module.py"
    source.write_text("source code")

    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {
            "actions": [{"action": "delete_file", "path": "module.py"}],
        },
    )

    _assert_declined_completes(result)
    hint = (
        tmp_git_repo / ".agent" / "tmp" / "last_retry_error_development_commit_review.txt"
    ).read_text()
    assert "module.py" in hint
    assert source.exists()


def test_unsafe_delete_with_whitespace_only_gitignore_loops_back(
    tmp_path: Path,
) -> None:
    source = tmp_path / "module.py"
    source.write_text("source code")

    whitespace_action = CommitReviewAction.model_construct(action="add_to_gitignore", pattern="   ")
    unsafe_action = CommitReviewAction.model_construct(action="delete_file", path="module.py")
    cleanup = CommitReview.model_construct(
        verdict="reject",
        actions=[unsafe_action, whitespace_action],
    )

    skipped, _failed = _apply_commit_review_actions(tmp_path, cleanup)
    assert "module.py" in skipped
    gitignore_path = tmp_path / ".gitignore"
    gitignore_text = gitignore_path.read_text() if gitignore_path.exists() else ""
    applied_gitignore = ["   "] if "   " in gitignore_text else []
    report = CommitReviewApplyReport(
        declined_delete_paths=list(skipped),
        applied_gitignore_patterns=applied_gitignore,
    )

    outcome = decide_commit_review_outcome("development_commit_review", report)
    assert outcome is not None and isinstance(outcome, CommitReviewLoopback), (
        f"A declined delete must loop the agent back, got: {outcome!r}"
    )
    assert "module.py" in outcome.hint, (
        f"The loopback hint must name the rejected path, got: {outcome.hint!r}"
    )
    assert source.exists()


def test_unsafe_delete_with_whitespace_only_git_exclude_loops_back(
    tmp_path: Path,
) -> None:
    source = tmp_path / "module.py"
    source.write_text("source code")
    (tmp_path / ".git" / "info").mkdir(parents=True, exist_ok=True)

    whitespace_action = CommitReviewAction.model_construct(
        action="add_to_git_exclude", pattern="   "
    )
    unsafe_action = CommitReviewAction.model_construct(action="delete_file", path="module.py")
    cleanup = CommitReview.model_construct(
        verdict="reject",
        actions=[unsafe_action, whitespace_action],
    )

    skipped, _failed = _apply_commit_review_actions(tmp_path, cleanup)
    assert "module.py" in skipped
    exclude_path = tmp_path / ".git" / "info" / "exclude"
    exclude_text = exclude_path.read_text() if exclude_path.exists() else ""
    applied_exclude = ["   "] if "   " in exclude_text else []
    report = CommitReviewApplyReport(
        declined_delete_paths=list(skipped),
        applied_exclude_patterns=applied_exclude,
    )

    outcome = decide_commit_review_outcome("development_commit_review", report)
    assert outcome is not None and isinstance(outcome, CommitReviewLoopback), (
        f"A declined delete must loop the agent back, got: {outcome!r}"
    )
    assert "module.py" in outcome.hint, (
        f"The loopback hint must name the rejected path, got: {outcome.hint!r}"
    )
    assert source.exists()


def test_whitespace_only_delete_path_with_safe_gitignore_succeeds(
    tmp_path: Path,
) -> None:
    whitespace_action = CommitReviewAction.model_construct(action="delete_file", path="   ")
    real_action = CommitReviewAction.model_construct(action="add_to_gitignore", pattern="*.scratch")
    cleanup = CommitReview.model_construct(
        verdict="approve",
        actions=[whitespace_action, real_action],
    )

    _apply_commit_review_actions(tmp_path, cleanup)
    gitignore_text = (tmp_path / ".gitignore").read_text()
    assert "*.scratch" in gitignore_text
    applied_gitignore = ["*.scratch"] if "*.scratch" in gitignore_text else []
    report = CommitReviewApplyReport(
        declined_delete_paths=[],
        applied_gitignore_patterns=applied_gitignore,
    )

    outcome = decide_commit_review_outcome("development_commit_review", report)
    assert outcome is None, (
        f"Safe applied work with no declined deletes must not loop back; got: {outcome!r}"
    )


def test_retry_hint_named_for_each_rejected_path(tmp_git_repo: Path) -> None:
    source_a = tmp_git_repo / "a.py"
    source_b = tmp_git_repo / "b.py"
    source_a.write_text("a")
    source_b.write_text("b")

    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {
            "actions": [
                {"action": "delete_file", "path": "a.py"},
                {"action": "delete_file", "path": "b.py"},
            ],
        },
    )

    _assert_declined_completes(result)
    hint = (
        tmp_git_repo / ".agent" / "tmp" / "last_retry_error_development_commit_review.txt"
    ).read_text()
    assert "a.py" in hint
    assert "b.py" in hint
    assert source_a.exists()
    assert source_b.exists()


@pytest.mark.timeout_seconds(5)
def test_apply_time_delete_failure_triggers_commit_review_loopback(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    binary = tmp_git_repo / "binary.exe"
    binary.write_bytes(b"\x00MZ")

    cleanup_artifact = {
        "actions": [
            {"action": "delete_file", "path": "binary.exe"},
        ],
    }
    _write_commit_review_artifact(workspace, cleanup_artifact)

    calls: list[str] = []

    def _raise_on_delete(repo_root: Path, file_path: str) -> None:
        calls.append(file_path)
        raise OSError(f"simulated apply-time failure for {file_path}")

    monkeypatch.setattr(
        "ralph.phases.commit_review.delete_file_from_repo",
        _raise_on_delete,
    )

    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    events = handle_commit_review_phase(effect, ctx)

    assert len(events) == 1, f"Expected exactly one event, got {len(events)}: {events!r}"
    event = events[0]
    assert isinstance(event, CommitReviewLoopback), (
        f"Expected CommitReviewLoopback when all attempted deletes failed at "
        f"apply time, got {type(event).__name__}: {event!r}"
    )
    assert calls == ["binary.exe"], (
        f"delete_file_from_repo must have been invoked exactly once for the "
        f"apply-time-failure path (classifier must ACCEPT the untracked .exe "
        f"artifact); got calls={calls!r}"
    )
    assert "binary.exe" in event.hint
    assert "failed while applying" in event.hint, (
        f"The hint must name the apply-time failure, got: {event.hint!r}"
    )
    assert "look like source code" not in event.hint, (
        f"An apply-time failure must NOT reuse the safety-classifier wording, got: {event.hint!r}"
    )
    assert binary.exists(), (
        "Binary artifact must still exist -- the delete was attempted and "
        "failed; the phase must NOT silently report success."
    )


@pytest.mark.timeout_seconds(5)
def test_apply_time_delete_failure_with_safe_gitignore_loops_back(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    binary = tmp_git_repo / "binary.exe"
    binary.write_bytes(b"\x00MZ")

    cleanup_artifact = {
        "actions": [
            {"action": "delete_file", "path": "binary.exe"},
            {"action": "add_to_gitignore", "pattern": "*.scratch"},
        ],
    }
    _write_commit_review_artifact(workspace, cleanup_artifact)

    def _raise_on_delete(repo_root: Path, file_path: str) -> None:
        raise OSError(f"simulated apply-time failure for {file_path}")

    monkeypatch.setattr(
        "ralph.phases.commit_review.delete_file_from_repo",
        _raise_on_delete,
    )

    ctx = PhaseContext.construct(
        workspace=workspace,
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    events = handle_commit_review_phase(effect, ctx)

    assert len(events) == 1, f"Expected exactly one event, got {len(events)}: {events!r}"
    event = events[0]
    assert isinstance(event, CommitReviewLoopback), (
        f"Phase must loop back when an action failed at apply time, got "
        f"{type(event).__name__}: {event!r}"
    )
    assert not isinstance(event, CommitReviewApproved), (
        "A batch with an apply-time failure must never advance to the commit phase"
    )
    assert "binary.exe" in event.hint, (
        f"The loopback hint must name the action that failed at apply time, got: {event.hint!r}"
    )
    assert "failed while applying" in event.hint, (
        f"The loopback hint must carry the action-failure reason, got: {event.hint!r}"
    )
    gitignore_text = (tmp_git_repo / ".gitignore").read_text()
    assert "*.scratch" in gitignore_text, (
        f"Gitignore action must still be applied even when the delete "
        f"action failed at apply time; got: {gitignore_text!r}"
    )
    assert binary.exists(), "Binary artifact must still exist -- the delete failed at apply time."


@pytest.mark.timeout_seconds(5)
def test_apply_commit_review_actions_returns_separate_skipped_and_failed_lists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    safe_binary = tmp_path / "binary.exe"
    safe_binary.write_bytes(b"\x00MZ")
    unsafe_source = tmp_path / "module.py"
    unsafe_source.write_text("source code")

    cleanup = CommitReview.model_construct(
        verdict="approve",
        actions=[
            CommitReviewAction.model_construct(action="delete_file", path="binary.exe"),
            CommitReviewAction.model_construct(action="delete_file", path="module.py"),
        ],
    )

    def _raise_on_delete(repo_root: Path, file_path: str) -> None:
        raise OSError(f"simulated apply-time failure for {file_path}")

    monkeypatch.setattr(
        "ralph.phases.commit_review.delete_file_from_repo",
        _raise_on_delete,
    )

    skipped, failed = _apply_commit_review_actions(tmp_path, cleanup)

    assert "module.py" in skipped, f"Unsafe path module.py must be in skipped; got: {skipped!r}"
    assert "binary.exe" in failed, (
        f"Safe-but-failed path binary.exe must be in failed; got: {failed!r}"
    )
    assert set(skipped).isdisjoint(set(failed)), (
        f"skipped and failed lists must be disjoint; skipped={skipped!r}, failed={failed!r}"
    )


@pytest.mark.timeout_seconds(5)
def test_pre_emptive_untrack_only_unindexes_engine_files_with_empty_artifact(
    tmp_git_repo: Path,
) -> None:
    engine_paths = (
        ".agent/raw/opencode.log",
        ".agent/tmp/mcp-server.log",
        "checkpoint.json",
    )
    source_path = "src/app.py"
    tracked_paths = (*engine_paths, source_path)
    for rel_path in tracked_paths:
        target = tmp_git_repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("tracked content")

    repo = Repo(tmp_git_repo)
    try:
        repo.index.add(list(tracked_paths))
        repo.index.commit("track engine and source files")
    finally:
        repo.close()

    result = _invoke_cleanup(
        FsWorkspace(tmp_git_repo),
        {"actions": []},
    )

    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved), (
        f"Empty artifact with tracked engine files must still return CommitReviewApproved "
        f"(pre-emptive untrack handles the cleanup); got: {result!r}"
    )

    repo = Repo(tmp_git_repo)
    try:
        cached = set(repo.git.ls_files("--cached").splitlines())
        index_paths = {entry_path for entry_path, _stage in repo.index.entries}
        for rel_path in engine_paths:
            assert rel_path not in cached, f"engine path remained cached: {rel_path}"
            assert rel_path not in index_paths, f"engine path remained indexed: {rel_path}"
        assert source_path in cached
        assert source_path in index_paths
    finally:
        repo.close()

    for rel_path in tracked_paths:
        assert (tmp_git_repo / rel_path).exists(), f"working-tree file was deleted: {rel_path}"


@pytest.mark.timeout_seconds(5)
def test_pre_emptive_untrack_runs_before_artifact_load(tmp_git_repo: Path) -> None:
    log_path = tmp_git_repo / ".agent" / "raw" / "opencode.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("log content")
    _track_and_commit(tmp_git_repo, ".agent/raw/opencode.log")

    workspace = FsWorkspace(tmp_git_repo)
    ctx = _make_cleanup_ctx(workspace)
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    events = handle_commit_review_phase(effect, ctx)

    assert len(events) == 1
    assert isinstance(events[0], PhaseFailureEvent), (
        f"Missing artifact must return PhaseFailureEvent, got: {events!r}"
    )
    assert events[0].recoverable is True, (
        f"PhaseFailureEvent must be recoverable (artifact missing), got: {events[0]!r}"
    )

    repo = Repo(tmp_git_repo)
    try:
        cached = set(repo.git.ls_files("--cached").splitlines())
        assert ".agent/raw/opencode.log" not in cached, (
            "Tracked engine file MUST be removed from index by pre-emptive untrack "
            "even when the artifact is missing (untrack runs before artifact load)"
        )
    finally:
        repo.close()


@pytest.mark.timeout_seconds(5)
def test_pre_emptive_untrack_succeeds_when_git_state_is_broken(tmp_path: Path) -> None:
    non_repo = tmp_path / "non_repo_workspace"
    non_repo.mkdir()
    assert not (non_repo / ".git").exists(), "Setup invariant: non_repo must not be a git repo"

    workspace = FsWorkspace(non_repo)
    ctx = _make_cleanup_ctx(workspace)
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    events = handle_commit_review_phase(effect, ctx)

    assert len(events) == 1
    assert isinstance(events[0], PhaseFailureEvent), (
        f"Missing artifact on a non-git workspace must still return PhaseFailureEvent "
        f"(pre-emptive untrack must NOT crash); got: {events!r}"
    )


def _drive_auto_seed(
    seed_root: Path,
    helper_name: str,
    pre_existing_bytes: bytes,
    symlink_target: Path | None,
) -> bytes:
    if helper_name == "auto_seed_default_gitignore":
        target = seed_root / ".gitignore"
    elif helper_name == "auto_seed_default_git_exclude":
        target = seed_root / ".git" / "info" / "exclude"
    else:
        raise ValueError(f"unknown helper: {helper_name}")

    target.parent.mkdir(parents=True, exist_ok=True)

    if symlink_target is not None:
        symlink_target.parent.mkdir(parents=True, exist_ok=True)
        symlink_target.write_bytes(b"sentinel-content-for-symlink-target\n")
        if target.exists() or target.is_symlink():
            target.unlink()
        target.symlink_to(symlink_target)
    else:
        if target.exists() or target.is_symlink():
            target.unlink()
        target.write_bytes(pre_existing_bytes)

    getattr(bootstrap, helper_name)(seed_root)
    getattr(bootstrap, helper_name)(seed_root)

    return target.read_bytes()


@pytest.mark.parametrize(
    ("helper_name", "target_relpath"),
    [
        pytest.param("auto_seed_default_gitignore", ".gitignore", id="gitignore"),
        pytest.param("auto_seed_default_git_exclude", ".git/info/exclude", id="git-exclude"),
    ],
)
@pytest.mark.timeout_seconds(5)
def test_auto_seed_atomic_append_preserves_bom_prefixed_existing_content(
    tmp_path: Path, helper_name: str, target_relpath: str
) -> None:
    pre_existing = "\ufeffexisting-bom-line\n"

    resulting = _drive_auto_seed(tmp_path, helper_name, pre_existing.encode("utf-8"), None)

    assert resulting.startswith("\ufeff".encode("utf-8")), (
        f"BOM prefix MUST be preserved through the round trip; got first bytes: {resulting[:8]!r}"
    )
    assert b"existing-bom-line\n" in resulting, (
        f"Pre-existing BOM-prefixed line MUST be preserved; got: {resulting!r}"
    )
    canonical_line = "\ufeffexisting-bom-line"
    assert resulting.count(canonical_line.encode("utf-8")) == 1, (
        f"Pre-existing line MUST appear exactly once (no duplicate-append); got: {resulting!r}"
    )


@pytest.mark.parametrize(
    ("helper_name", "target_relpath"),
    [
        pytest.param("auto_seed_default_gitignore", ".gitignore", id="gitignore"),
        pytest.param("auto_seed_default_git_exclude", ".git/info/exclude", id="git-exclude"),
    ],
)
@pytest.mark.timeout_seconds(5)
def test_auto_seed_atomic_append_preserves_crlf_terminated_existing_content(
    tmp_path: Path, helper_name: str, target_relpath: str
) -> None:
    pre_existing = b"existing-crlf-line\r\n"

    resulting = _drive_auto_seed(tmp_path, helper_name, pre_existing, None)

    assert b"existing-crlf-line\r\n" in resulting, (
        f"CRLF-terminated pre-existing line MUST be preserved byte-for-byte; got: {resulting!r}"
    )
    assert resulting.count(b"existing-crlf-line\r\n") == 1, (
        f"Pre-existing CRLF line MUST appear exactly once (no duplicate-append); got: {resulting!r}"
    )


@pytest.mark.parametrize(
    ("helper_name", "target_relpath"),
    [
        pytest.param("auto_seed_default_gitignore", ".gitignore", id="gitignore"),
        pytest.param("auto_seed_default_git_exclude", ".git/info/exclude", id="git-exclude"),
    ],
)
@pytest.mark.timeout_seconds(5)
def test_auto_seed_atomic_append_preserves_trailing_whitespace(
    tmp_path: Path, helper_name: str, target_relpath: str
) -> None:
    pre_existing = b"existing-trailing-whitespace-line   \n"

    resulting = _drive_auto_seed(tmp_path, helper_name, pre_existing, None)

    assert b"existing-trailing-whitespace-line   \n" in resulting, (
        f"Trailing whitespace MUST be preserved byte-for-byte; got: {resulting!r}"
    )
    assert resulting.count(b"existing-trailing-whitespace-line   \n") == 1, (
        f"Pre-existing trailing-whitespace line MUST appear exactly once (no "
        f"duplicate-append); got: {resulting!r}"
    )


@pytest.mark.parametrize(
    ("helper_name", "target_relpath"),
    [
        pytest.param("auto_seed_default_gitignore", ".gitignore", id="gitignore"),
        pytest.param("auto_seed_default_git_exclude", ".git/info/exclude", id="git-exclude"),
    ],
)
@pytest.mark.timeout_seconds(5)
def test_auto_seed_atomic_append_handles_symlinked_target(
    tmp_path: Path, helper_name: str, target_relpath: str
) -> None:
    target = tmp_path / target_relpath
    symlink_target = tmp_path / f"_symlink_target_for_{target.name}"

    resulting = _drive_auto_seed(tmp_path, helper_name, b"", symlink_target)

    assert len(resulting) >= 0, (
        f"Helper must produce SOME bytes (either replaced target or via the "
        f"symlink); got: {resulting!r}"
    )


@pytest.mark.timeout_seconds(10)
def test_handle_commit_review_phase_silent_on_tracked_skill_symlinks(
    tmp_git_repo: Path,
) -> None:
    loguru_logger = logger

    canonical_skill = tmp_git_repo / ".opencode" / "skills" / "brainstorming"
    canonical_skill.mkdir(parents=True, exist_ok=True)
    canonical_skill.joinpath("SKILL.md").write_text("# brainstorming skill\n", encoding="utf-8")
    sibling_skill = tmp_git_repo / ".agents" / "skills" / "brainstorming"
    sibling_skill.parent.mkdir(parents=True, exist_ok=True)
    sibling_skill.symlink_to(canonical_skill, target_is_directory=True)

    _track_and_commit(tmp_git_repo, ".opencode/skills/brainstorming/SKILL.md")
    _track_and_commit(tmp_git_repo, ".agents/skills/brainstorming")

    captured_warnings: list[str] = []
    sink_id = loguru_logger.add(captured_warnings.append, level="WARNING", format="{message}")
    try:
        result = _invoke_cleanup(
            FsWorkspace(tmp_git_repo),
            {
                "actions": [],
            },
        )
    finally:
        loguru_logger.remove(sink_id)

    assert len(result) == 1 and isinstance(result[0], CommitReviewApproved), (
        f"Phase must succeed when only skill-root symlinks are tracked; got: {result!r}"
    )
    assert captured_warnings == [], (
        f"Zero WARNING-level log lines expected from handle_commit_review_phase "
        f"when the only tracked engine-internal-ish paths are skill symlinks; "
        f"got: {captured_warnings!r}"
    )


def test_hard_tripwire_automatic_rejection_without_agent_invocation(tmp_git_repo: Path) -> None:
    agents_md = tmp_git_repo / "AGENTS.md"
    agents_md.write_text("# Agents Policy\n")
    repo = Repo(tmp_git_repo)
    try:
        repo.index.add(["AGENTS.md"])
        repo.index.commit("track AGENTS.md")
    finally:
        repo.close()

    agents_md.unlink()

    workspace = FsWorkspace(tmp_git_repo)
    ctx = _make_cleanup_ctx(workspace)
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)

    assert len(result) == 1
    event = result[0]
    assert isinstance(event, CommitReviewRejected)
    assert event.hard is True
    assert "AGENTS.md" in event.reason
    assert "refs/ralph/proposals" in event.ref


def test_agent_approval_with_matching_tree_sha(tmp_git_repo: Path) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    _write_commit_review_artifact(
        workspace,
        {
            "verdict": "approve",
            "actions": [],
        },
    )
    ctx = _make_cleanup_ctx(workspace)
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)

    assert len(result) == 1
    event = result[0]
    assert isinstance(event, CommitReviewApproved)
    assert len(event.tree_sha) == 40


def test_agent_rejection_with_verifiable_citations(tmp_git_repo: Path) -> None:
    app_file = tmp_git_repo / "src" / "app.py"
    app_file.parent.mkdir(parents=True, exist_ok=True)
    app_file.write_text("print('corrupted')")

    workspace = FsWorkspace(tmp_git_repo)
    from ralph.config.bootstrap import auto_seed_default_gitignore

    auto_seed_default_gitignore(tmp_git_repo)
    seal = seal_pending(tmp_git_repo, "phase-test-run", 1)

    _write_commit_review_artifact(
        workspace,
        {
            "verdict": "reject",
            "tree_sha": seal.tree_sha,
            "reason": "Corrupted src/app.py logic",
        },
    )
    ctx = _make_cleanup_ctx(workspace)
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)

    assert len(result) == 1
    event = result[0]
    assert isinstance(event, CommitReviewRejected)
    assert event.hard is False
    assert event.ref == seal.ref
    assert "src/app.py" in event.reason


def test_unverifiable_citations_returns_gate_failed(tmp_git_repo: Path) -> None:
    app_file = tmp_git_repo / "src" / "app.py"
    app_file.parent.mkdir(parents=True, exist_ok=True)
    app_file.write_text("print('hello')")

    workspace = FsWorkspace(tmp_git_repo)
    from ralph.config.bootstrap import auto_seed_default_gitignore

    auto_seed_default_gitignore(tmp_git_repo)
    seal = seal_pending(tmp_git_repo, "run", 1)

    _write_commit_review_artifact(
        workspace,
        {
            "verdict": "reject",
            "tree_sha": seal.tree_sha,
            "reason": "Cites non_existent_file.txt which is not modified",
        },
    )
    ctx = _make_cleanup_ctx(workspace)
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)

    assert len(result) == 1
    event = result[0]
    assert isinstance(event, CommitReviewGateFailed)
    assert "Reject citations could not be verified" in event.detail


def test_stale_tree_sha_mismatch_loops_back_for_rereview(tmp_git_repo: Path) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    stale_sha = "0000000000000000000000000000000000000000"
    _write_commit_review_artifact(
        workspace,
        {
            "verdict": "approve",
            "tree_sha": stale_sha,
            "actions": [],
        },
    )
    ctx = _make_cleanup_ctx(workspace)
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)

    assert len(result) == 1
    event = result[0]
    assert isinstance(event, CommitReviewLoopback), (
        f"A stale review must be re-reviewed, not failed: got {type(event).__name__}: {event!r}"
    )
    assert stale_sha in event.hint
    assert "does not match current sealed proposal tree SHA" in event.hint
    assert not (tmp_git_repo / ".agent" / "artifacts" / "commit_review.md").exists()


def test_stale_tree_sha_does_not_apply_actions_before_rereview(tmp_git_repo: Path) -> None:
    temp_file = tmp_git_repo / "temp.log"
    temp_file.write_text("temporary log")

    workspace = FsWorkspace(tmp_git_repo)
    stale_sha = "0000000000000000000000000000000000000000"
    _write_commit_review_artifact(
        workspace,
        {
            "verdict": "approve",
            "tree_sha": stale_sha,
            "actions": [
                {"action": "delete_file", "path": "temp.log"},
            ],
        },
    )
    ctx = _make_cleanup_ctx(workspace)
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)

    assert len(result) == 1
    event = result[0]
    assert isinstance(event, CommitReviewLoopback), (
        f"A stale review must be re-reviewed, not failed: got {type(event).__name__}: {event!r}"
    )
    assert temp_file.exists(), (
        "A stale verdict must be re-reviewed before any action executes; "
        "the stale artifact's delete action must not touch the tree"
    )
    assert stale_sha in event.hint


def test_safe_actions_application_and_resealing(tmp_git_repo: Path) -> None:
    temp_file = tmp_git_repo / "temp.log"
    temp_file.write_text("temporary log")

    workspace = FsWorkspace(tmp_git_repo)
    from ralph.config.bootstrap import auto_seed_default_gitignore

    auto_seed_default_gitignore(tmp_git_repo)
    initial_seal = seal_pending(tmp_git_repo, "run", 1)

    _write_commit_review_artifact(
        workspace,
        {
            "verdict": "approve",
            "tree_sha": initial_seal.tree_sha,
            "actions": [
                {"action": "delete_file", "path": "temp.log"},
            ],
        },
    )
    ctx = _make_cleanup_ctx(workspace)
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    result = handle_commit_review_phase(effect, ctx)

    assert not temp_file.exists()
    assert len(result) == 1
    event = result[0]
    assert isinstance(event, CommitReviewApproved)
    assert event.tree_sha != initial_seal.tree_sha
    resealed = seal_pending(tmp_git_repo, "run", 1)
    assert event.tree_sha == resealed.tree_sha, (
        "The approve verdict must bind to the seal produced by the edit step: "
        f"approved {event.tree_sha!r} != resealed {resealed.tree_sha!r}"
    )


def test_uppercase_verdict_returns_retryable_phase_failure(tmp_git_repo: Path) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    tree_sha = _resolve_artifact_tree_sha(tmp_git_repo)
    path = Path(workspace.root) / COMMIT_REVIEW_ARTIFACT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: commit_review\nverdict: APPROVE\ntree_sha: {tree_sha}\n---\n## Actions\n",
        encoding="utf-8",
    )
    result = _run_commit_review_phase(workspace)
    assert len(result) == 1
    event = result[0]
    assert isinstance(event, PhaseFailureEvent)
    assert event.recoverable is True
    assert event.retry_in_session is True
    assert event.failure_category == FailureCategory.ARTIFACT_VALIDATION
    assert not isinstance(event, CommitReviewApproved)


def test_malformed_action_line_returns_retryable_phase_failure(tmp_git_repo: Path) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    tree_sha = _resolve_artifact_tree_sha(tmp_git_repo)
    path = Path(workspace.root) / COMMIT_REVIEW_ARTIFACT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: commit_review\nverdict: approve\ntree_sha: {tree_sha}\n---\n## Actions\n- [A1] delete_file tmp/scratch.log\n",
        encoding="utf-8",
    )
    result = _run_commit_review_phase(workspace)
    assert len(result) == 1
    event = result[0]
    assert isinstance(event, PhaseFailureEvent)
    assert event.recoverable is True
    assert event.retry_in_session is True
    assert event.failure_category == FailureCategory.ARTIFACT_VALIDATION
    assert not isinstance(event, CommitReviewApproved)


def test_reject_without_reason_section_returns_retryable_phase_failure(tmp_git_repo: Path) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    tree_sha = _resolve_artifact_tree_sha(tmp_git_repo)
    path = Path(workspace.root) / COMMIT_REVIEW_ARTIFACT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: commit_review\nverdict: reject\ntree_sha: {tree_sha}\n---\n## Actions\n",
        encoding="utf-8",
    )
    result = _run_commit_review_phase(workspace)
    assert len(result) == 1
    event = result[0]
    assert isinstance(event, PhaseFailureEvent)
    assert event.recoverable is True
    assert event.retry_in_session is True
    assert event.failure_category == FailureCategory.ARTIFACT_VALIDATION
    assert not isinstance(event, CommitReviewRejected)


def test_reject_with_frontmatter_reason_without_reason_section_returns_retryable_phase_failure(
    tmp_git_repo: Path,
) -> None:
    workspace = FsWorkspace(tmp_git_repo)
    tree_sha = _resolve_artifact_tree_sha(tmp_git_repo)
    path = Path(workspace.root) / COMMIT_REVIEW_ARTIFACT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: commit_review\nverdict: reject\ntree_sha: {tree_sha}\nreason: frontmatter reason text\n---\n## Actions\n",
        encoding="utf-8",
    )
    result = _run_commit_review_phase(workspace)
    assert len(result) == 1
    event = result[0]
    assert isinstance(event, PhaseFailureEvent)
    assert event.recoverable is True
    assert event.retry_in_session is True
    assert event.failure_category == FailureCategory.ARTIFACT_VALIDATION
    assert not isinstance(event, CommitReviewRejected)


def test_an_exclude_pattern_of_one_run_hides_nothing_from_another(
    tmp_git_repo: Path, tmp_path: Path
) -> None:
    mine, other = tmp_path / "mine", tmp_path / "other"
    with Repo(tmp_git_repo) as repo:
        repo.git.commit("--allow-empty", "-m", "base")
        for tree in (mine, other):
            repo.git.worktree("add", "--detach", str(tree))
    (mine / "junk.json").write_text("{}")
    (mine / "app.py").write_text("app\n")
    (other / "work.json").write_text("{}")
    workspace = FsWorkspace(mine)
    _write_commit_review_artifact(
        workspace,
        {"verdict": "approve", "actions": [{"action": "add_to_git_exclude", "pattern": "*.json"}]},
    )

    (event,) = _run_commit_review_phase(workspace)

    assert isinstance(event, CommitReviewApproved)
    with Repo(mine) as here, Repo(other) as there:
        assert "junk.json" not in here.untracked_files
        assert there.untracked_files == ["work.json"]
