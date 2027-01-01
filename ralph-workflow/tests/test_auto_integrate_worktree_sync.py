from __future__ import annotations

import importlib
import os
import shlex
import subprocess
from pathlib import Path

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git.merge import branch_sha
from ralph.pipeline.auto_integrate import (
    auto_integrate_after_commit as _auto_integrate_after_commit,
)
from ralph.pipeline.rebase_state import RebaseState
from ralph.workspace.scope import WorkspaceScope

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_reclaim_restores_a_deletion_and_names_the_snapshot_when_it_cannot": (
        "the checkout is cleared by one git call now instead of a reset and a clean, so the "
        "injected failure comes after that call took effect; the message names a command for "
        "single files, because the old one for the whole folder replaced newer text"
    ),
}

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]


def auto_integrate_after_commit(
    config: UnifiedConfig,
    workspace_scope: WorkspaceScope,
    state: RebaseState,
    **kwargs: object,
) -> RebaseState | None:
    kwargs.setdefault("sleep", lambda _seconds: None)
    kwargs.setdefault("jitter", lambda: 0.0)
    return _auto_integrate_after_commit(config, workspace_scope, state, **kwargs)


def _run(
    repo_root: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ("git", *args),
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
        env=None if env is None else {**os.environ, **env},
    )


def _base_branch(repo_root: Path) -> str:
    head_file = repo_root / ".git" / "HEAD"
    try:
        head_content = head_file.read_text(encoding="utf-8").strip()
        if head_content.startswith("ref: refs/heads/"):
            return head_content.removeprefix("ref: refs/heads/")
    except OSError:
        pass
    from git import Repo

    return Repo(repo_root).active_branch.name


def _commit(repo_root: Path, filename: str, content: str, message: str) -> str:
    from git import Repo

    path = repo_root / filename
    path.write_text(content, encoding="utf-8")
    repo = Repo(repo_root)
    try:
        repo.index.add([filename])
        commit = repo.index.commit(message)
        assert commit.hexsha
        return commit.hexsha
    finally:
        repo.close()


def _config(target: str) -> UnifiedConfig:
    return UnifiedConfig.model_validate(
        {"general": {"auto_integrate_enabled": True, "auto_integrate_target": target}}
    )


def _add_worktree(repo_root: Path, path: Path, branch: str) -> None:
    assert _run(repo_root, "worktree", "add", "-b", branch, str(path)).returncode == 0


def test_reclaim_regression_snapshot_failure_restores_the_original_index(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main = _base_branch(tmp_git_repo)
    tracked = tmp_git_repo / "tracked.txt"
    _commit(tmp_git_repo, tracked.name, "base\n", "seed tracked file")
    tracked.write_text("unstaged\n", encoding="utf-8")
    assert _run(tmp_git_repo, "add", tracked.name).returncode == 0
    tracked.write_text("staged plus unstaged\n", encoding="utf-8")
    untracked = tmp_git_repo / "untracked.txt"
    untracked.write_text("untracked\n", encoding="utf-8")
    before_status = _run(tmp_git_repo, "status", "--porcelain=v1", "-z").stdout
    before_cached = _run(tmp_git_repo, "diff", "--cached", "--binary").stdout
    reclaim_module = importlib.import_module("ralph.pipeline._auto_integrate_reclaim")
    original_run_git = reclaim_module.run_git

    def fail_commit(args: tuple[str, ...], **kwargs: object) -> object:
        if kwargs.get("label") == "auto-integrate:reclaim-commit":
            return subprocess.CompletedProcess(args, 1, "", "injected failure")
        return original_run_git(args, **kwargs)

    monkeypatch.setattr(reclaim_module, "run_git", fail_commit)

    assert reclaim_module.reclaim_dirty_target_worktree(tmp_git_repo, main) is None
    assert _run(tmp_git_repo, "status", "--porcelain=v1", "-z").stdout == before_status
    assert _run(tmp_git_repo, "diff", "--cached", "--binary").stdout == before_cached
    assert tracked.read_text(encoding="utf-8") == "staged plus unstaged\n"
    assert untracked.read_text(encoding="utf-8") == "untracked\n"


def test_reclaim_regression_stage_failure_restores_the_original_index(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main = _base_branch(tmp_git_repo)
    tracked = tmp_git_repo / "tracked.txt"
    _commit(tmp_git_repo, tracked.name, "base\n", "seed tracked file")
    tracked.write_text("staged\n", encoding="utf-8")
    assert _run(tmp_git_repo, "add", tracked.name).returncode == 0
    tracked.write_text("staged plus unstaged\n", encoding="utf-8")
    untracked = tmp_git_repo / "untracked.txt"
    untracked.write_text("untracked\n", encoding="utf-8")
    before_status = _run(tmp_git_repo, "status", "--porcelain=v1", "-z").stdout
    before_cached = _run(tmp_git_repo, "diff", "--cached", "--binary").stdout
    reclaim_module = importlib.import_module("ralph.pipeline._auto_integrate_reclaim")
    original_run_git = reclaim_module.run_git

    def fail_stage(args: tuple[str, ...], **kwargs: object) -> object:
        result = original_run_git(args, **kwargs)
        if kwargs.get("label") == "auto-integrate:reclaim-stage":
            return subprocess.CompletedProcess(args, 1, "", "injected failure after staging")
        return result

    monkeypatch.setattr(reclaim_module, "run_git", fail_stage)

    assert reclaim_module.reclaim_dirty_target_worktree(tmp_git_repo, main) is None
    assert _run(tmp_git_repo, "status", "--porcelain=v1", "-z").stdout == before_status
    assert _run(tmp_git_repo, "diff", "--cached", "--binary").stdout == before_cached
    assert tracked.read_text(encoding="utf-8") == "staged plus unstaged\n"
    assert untracked.read_text(encoding="utf-8") == "untracked\n"


def test_reclaim_refuses_a_feature_worktree(
    tmp_git_repo: Path,
) -> None:
    main = _base_branch(tmp_git_repo)
    _commit(tmp_git_repo, "tracked.txt", "base\n", "seed tracked file")
    feature = tmp_git_repo.parent / "feature-owner"
    _add_worktree(tmp_git_repo, feature, "feature-owner")
    dirty = feature / "feature.txt"
    dirty.write_text("must survive\n", encoding="utf-8")

    reclaim_module = importlib.import_module("ralph.pipeline._auto_integrate_reclaim")

    assert reclaim_module.reclaim_dirty_target_worktree(feature, main) is None
    assert dirty.read_text(encoding="utf-8") == "must survive\n"


def test_reclaim_regression_prunes_expired_and_excess_snapshot_refs(
    tmp_git_repo: Path,
) -> None:
    main = _base_branch(tmp_git_repo)
    _commit(tmp_git_repo, "tracked.txt", "base\n", "seed tracked file")
    reclaim_module = importlib.import_module("ralph.pipeline._auto_integrate_reclaim")
    prefix = f"refs/ralph-reclaim/{main}/"
    old_ref = f"{prefix}old"
    other_ref = "refs/ralph-reclaim/other-target/keep"
    tree = _run(tmp_git_repo, "write-tree").stdout.strip()
    old_commit = _run(
        tmp_git_repo,
        "commit-tree",
        tree,
        "-p",
        "HEAD",
        "-m",
        "old snapshot",
        env={
            "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
        },
    ).stdout.strip()
    assert _run(tmp_git_repo, "update-ref", old_ref, old_commit).returncode == 0
    assert _run(tmp_git_repo, "update-ref", other_ref, "HEAD").returncode == 0
    for index in range(reclaim_module._RECLAIM_REF_MAX_COUNT):
        ref = f"{prefix}recent-{index}"
        assert _run(tmp_git_repo, "update-ref", ref, "HEAD").returncode == 0

    dirty = tmp_git_repo / "tracked.txt"
    dirty.write_text("operator work\n", encoding="utf-8")

    reclamation = reclaim_module.reclaim_dirty_target_worktree(tmp_git_repo, main)

    assert reclamation is not None
    assert reclamation.snapshot_ref.startswith(prefix)
    assert reclamation.worktree_path == str(tmp_git_repo)
    assert reclamation.discarded_path_count == 1
    refs = _run(tmp_git_repo, "for-each-ref", "--format=%(refname)", prefix).stdout.splitlines()
    assert reclamation.snapshot_ref in refs
    assert old_ref not in refs
    assert len(refs) <= reclaim_module._RECLAIM_REF_MAX_COUNT
    assert (
        other_ref
        in _run(
            tmp_git_repo, "for-each-ref", "--format=%(refname)", "refs/ralph-reclaim/other-target/"
        ).stdout.splitlines()
    )


def test_dirty_checked_out_target_snapshots_then_lands(
    tmp_git_repo: Path,
) -> None:
    main = _base_branch(tmp_git_repo)
    _commit(tmp_git_repo, "tracked.txt", "base\n", "seed tracked file")
    feature = tmp_git_repo.parent / "feature-ff"
    _add_worktree(tmp_git_repo, feature, "feature-ff")
    _commit(feature, "feature.txt", "feature\n", "feature change")
    dirty_file = tmp_git_repo / "feature.txt"
    dirty_file.write_text("operator work\n", encoding="utf-8")

    outcome = auto_integrate_after_commit(_config(main), WorkspaceScope(feature), RebaseState())

    assert outcome is not None
    assert outcome.fast_forwarded is True
    assert outcome.reclaimed_worktree_path == str(tmp_git_repo)
    assert outcome.reclaim_snapshot_ref is not None
    assert outcome.reclaim_snapshot_ref.startswith(f"refs/ralph-reclaim/{main}/")
    assert outcome.reclaim_discarded_path_count == 1
    assert branch_sha(tmp_git_repo, main) == _run(feature, "rev-parse", "HEAD").stdout.strip()
    assert dirty_file.read_text(encoding="utf-8") == "feature\n"
    assert (tmp_git_repo / "feature.txt").exists()
    assert _run(tmp_git_repo, "status", "--porcelain").stdout == ""
    snapshots = _run(
        tmp_git_repo, "for-each-ref", "--format=%(refname)", "refs/ralph-reclaim"
    ).stdout
    assert f"refs/ralph-reclaim/{main}/" in snapshots


def test_reclaim_regression_discard_failure_restores_owner_state(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main = _base_branch(tmp_git_repo)
    tracked = tmp_git_repo / "tracked.txt"
    _commit(tmp_git_repo, tracked.name, "base\n", "seed tracked file")
    tracked.write_text("staged\n", encoding="utf-8")
    assert _run(tmp_git_repo, "add", tracked.name).returncode == 0
    tracked.write_text("staged plus unstaged\n", encoding="utf-8")
    untracked = tmp_git_repo / "untracked.txt"
    untracked.write_text("untracked\n", encoding="utf-8")
    before_status = _run(tmp_git_repo, "status", "--porcelain=v1", "-z").stdout
    before_cached = _run(tmp_git_repo, "diff", "--cached", "--binary").stdout
    reclaim_module = importlib.import_module("ralph.pipeline._auto_integrate_reclaim")
    original_run_git = reclaim_module.run_git

    def fail_clean(args: tuple[str, ...], **kwargs: object) -> object:
        if kwargs.get("label") == "auto-integrate:reclaim-clean":
            return subprocess.CompletedProcess(args, 1, "", "injected failure")
        return original_run_git(args, **kwargs)

    monkeypatch.setattr(reclaim_module, "run_git", fail_clean)

    assert reclaim_module.reclaim_dirty_target_worktree(tmp_git_repo, main) is None
    assert _run(tmp_git_repo, "status", "--porcelain=v1", "-z").stdout == before_status
    assert _run(tmp_git_repo, "diff", "--cached", "--binary").stdout == before_cached
    assert tracked.read_text(encoding="utf-8") == "staged plus unstaged\n"
    assert untracked.read_text(encoding="utf-8") == "untracked\n"


def test_reclaim_restores_a_deletion_and_names_the_snapshot_when_it_cannot(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main = _base_branch(tmp_git_repo)
    _commit(tmp_git_repo, "removed.txt", "base\n", "seed removed file")
    _commit(tmp_git_repo, "tracked.txt", "base\n", "seed tracked file")
    (tmp_git_repo / "removed.txt").unlink()
    (tmp_git_repo / "tracked.txt").write_text("unstaged\n", encoding="utf-8")
    before_status = _run(tmp_git_repo, "status", "--porcelain=v1", "-z").stdout
    reclaim_module = importlib.import_module("ralph.pipeline._auto_integrate_reclaim")
    original_run_git = reclaim_module.run_git
    failing = {"auto-integrate:reclaim-clean"}

    def fail(args: tuple[str, ...], **kwargs: object) -> object:
        if kwargs.get("label") == "auto-integrate:reclaim-clean":
            original_run_git(args, **kwargs)
        if kwargs.get("label") in failing:
            return subprocess.CompletedProcess(args, 1, "", "injected failure")
        return original_run_git(args, **kwargs)

    monkeypatch.setattr(reclaim_module, "run_git", fail)

    assert reclaim_module.reclaim_dirty_target_worktree(tmp_git_repo, main) is None
    assert _run(tmp_git_repo, "status", "--porcelain=v1", "-z").stdout == before_status

    failing.add("auto-integrate:reclaim-restore-tree")
    shown: list[str] = []
    sink = logger.add(lambda message: shown.append(str(message)), level="ERROR")
    try:
        assert reclaim_module.reclaim_dirty_target_worktree(tmp_git_repo, main) is None
    finally:
        logger.remove(sink)
    (message,) = [line for line in shown if "add its path to: " in line]
    command = shlex.split(message.partition("add its path to: ")[2])
    assert command[0] == "git"
    for name in ("removed.txt", "tracked.txt"):
        assert _run(tmp_git_repo, *command[1:], name).returncode == 0
    assert _run(tmp_git_repo, "status", "--porcelain=v1", "-z").stdout == before_status


def test_a_target_worktree_with_an_unfinished_stash_pop_is_reclaimed(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main = _base_branch(tmp_git_repo)
    _commit(tmp_git_repo, "tracked.txt", "base\n", "seed tracked file")
    (tmp_git_repo / "tracked.txt").write_text("stashed\n", encoding="utf-8")
    _run(tmp_git_repo, "stash")
    _commit(tmp_git_repo, "tracked.txt", "committed\n", "change tracked file")
    subprocess.run(["git", "stash", "pop"], cwd=tmp_git_repo, check=False, capture_output=True)
    before_index = _run(tmp_git_repo, "ls-files", "--stage").stdout
    before_text = (tmp_git_repo / "tracked.txt").read_text(encoding="utf-8")
    assert "stashed" in before_text
    assert _run(tmp_git_repo, "status", "--porcelain").stdout == "UU tracked.txt\n"
    reclaim_module = importlib.import_module("ralph.pipeline._auto_integrate_reclaim")
    original_run_git = reclaim_module.run_git

    def clean_fails(args: tuple[str, ...], **kwargs: object) -> object:
        if kwargs.get("label") == "auto-integrate:reclaim-clean":
            return subprocess.CompletedProcess(args, 1, "", "injected failure")
        return original_run_git(args, **kwargs)

    with monkeypatch.context() as failing:
        failing.setattr(reclaim_module, "run_git", clean_fails)
        assert reclaim_module.reclaim_dirty_target_worktree(tmp_git_repo, main) is None
    assert _run(tmp_git_repo, "ls-files", "--stage").stdout == before_index
    assert (tmp_git_repo / "tracked.txt").read_text(encoding="utf-8") == before_text

    reclaimed = reclaim_module.reclaim_dirty_target_worktree(tmp_git_repo, main)

    assert reclaimed is not None
    assert _run(tmp_git_repo, "status", "--porcelain").stdout == ""
    assert _run(tmp_git_repo, "show", f"{reclaimed.snapshot_ref}:tracked.txt").stdout == before_text


def test_dirty_checked_out_target_qualifies_its_backup_ref_with_owning_worktree(
    tmp_git_repo: Path,
) -> None:
    import hashlib

    from ralph.pipeline.auto_integrate_backup_refs import qualified_backup_ref

    main = _base_branch(tmp_git_repo)
    _commit(tmp_git_repo, "tracked.txt", "base\n", "seed tracked file")
    feature = tmp_git_repo.parent / "feature-qual"
    _add_worktree(tmp_git_repo, feature, "feature-qual")
    pre_sha = _commit(feature, "feature.txt", "feature\n", "feature change")

    outcome = auto_integrate_after_commit(_config(main), WorkspaceScope(feature), RebaseState())
    assert outcome is not None

    expected = qualified_backup_ref(str(feature), pre_sha)
    wt8 = expected.split("/")[2].split("-")[0]
    assert wt8 == hashlib.sha256(str(feature).encode("utf-8")).hexdigest()[:8]
    refs = _run(tmp_git_repo, "for-each-ref", "--format=%(refname)").stdout.splitlines()
    live = [r.strip() for r in refs if r.strip().startswith("refs/rebase-backup/")]
    for ref in live:
        parts = ref.split("/")[2].split("-")
        assert len(parts) == 3, f"unqualified backup ref survived: {ref!r}"
