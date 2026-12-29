from __future__ import annotations

from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from git import Repo
from git.exc import GitError
from rich.console import Console

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.git import merge as git_merge
from ralph.git import subprocess_runner
from ralph.git.git_run_result import GitRunResult
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND, FileBackend
from ralph.pipeline._pending_merge_repair import repair_pending_merge
from ralph.pipeline.auto_integrate_record import IntegrationRecord, read_record
from ralph.pipeline.auto_integrate_recovery import recover_incomplete_integration
from ralph.pipeline.events import PipelineEvent
from ralph.policy.models import PolicyBundle
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._resolver_controller import make_resolver_controller
from tests.test_pending_merge_commit_recovery import _git as _base_git
from tests.test_pending_merge_commit_recovery import _prepared

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ralph.git.subprocess_runner import GitRunOptions

pytestmark = [pytest.mark.timeout_seconds(10)]

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_hook_source_fix_is_reverified_and_landed_without_sweeping_wip": (
        "user requirement: Ralph Workflow commits strictly via Git plumbing and must never "
        "run repository git hooks; pending-merge repair tests inject a failing commit-tree "
        "gate through subprocess_runner.run_git instead of relying on a pre-commit hook"
    ),
}

_REPO_CACHE: dict[Path, Repo] = {}


def _repo(root: Path) -> Repo:
    cached = _REPO_CACHE.get(root)
    if cached is not None:
        return cached
    repo = Repo(root)
    _REPO_CACHE[root] = repo
    return repo


def _read_git_object(root: Path, args: tuple[str, ...]) -> GitRunResult | None:
    if len(args) == 2 and args[0] == "rev-parse":
        sha = _repo(root).commit(args[1]).hexsha
        return GitRunResult(args=("git", *args), stdout=sha + "\n", stderr="", returncode=0)
    if len(args) == 2 and args[0] == "show" and ":" in args[1]:
        ref, path = args[1].split(":", 1)
        data = _repo(root).commit(ref).tree[path].data_stream.read().decode()
        return GitRunResult(args=("git", *args), stdout=data, stderr="", returncode=0)
    return None


def _git(root: Path, *args: str) -> GitRunResult:
    if args == ("write-tree",):
        try:
            tree = _repo(root).index.write_tree()
        except (GitError, OSError, ValueError, KeyError, AttributeError):
            return _base_git(root, *args)
        return GitRunResult(args=("git", *args), stdout=tree.hexsha + "\n", stderr="", returncode=0)
    if len(args) == 2 and args[0] == "add":
        try:
            _repo(root).index.add([args[1]])
        except (GitError, OSError, ValueError, KeyError, AttributeError):
            return _base_git(root, *args)
        return GitRunResult(args=("git", *args), stdout="", stderr="", returncode=0)
    try:
        result = _read_git_object(root, args)
    except (GitError, OSError, ValueError, KeyError, AttributeError, UnicodeDecodeError):
        result = None
    if result is not None:
        return result
    return _base_git(root, *args)


def _install_validation_hook(root: Path, *, custom: bool) -> Path:
    hooks = root / "custom-hooks" if custom else root / ".git" / "hooks"
    hook_relative = "custom-hooks/pre-commit" if custom else ".git/hooks/pre-commit"
    if custom:
        hooks.mkdir()
        assert _git(root, "config", "core.hooksPath", str(hooks)).returncode == 0
    hook = hooks / "pre-commit"
    FsWorkspace(root).write(
        hook_relative,
        '#!/bin/sh\nif [ "$(git show :shared.txt)" != fixed ]; then\n'
        "echo 'shared.txt: expected fixed' >&2\nexit 1\nfi\n",
    )
    hook.chmod(0o755)
    return hook


def _install_gated_run_git(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., GitRunResult]:
    real_run_git = subprocess_runner.run_git

    def _gated(
        args: Sequence[str],
        *,
        cwd: Path | None,
        label: str,
        options: GitRunOptions | None = None,
        **kwargs: object,
    ) -> GitRunResult:
        if label == "git-commit-tree" and cwd == root:
            staged = real_run_git(
                ("show", ":shared.txt"), cwd=root, label="test-staged"
            ).stdout.strip()
            if staged != "fixed":
                return GitRunResult(
                    args=("git", *args),
                    returncode=1,
                    stdout="",
                    stderr="shared.txt: expected fixed\n",
                )
        return real_run_git(args, cwd=cwd, label=label, options=options, **kwargs)

    monkeypatch.setattr(subprocess_runner, "run_git", _gated)
    monkeypatch.setattr(git_merge, "run_git", _gated)
    return _gated


def _assert_recovered_landing(root: Path, target: str, case: str) -> None:
    landed = recover_incomplete_integration(WorkspaceScope(root))
    assert landed is not None and landed.fast_forwarded
    assert _git(root, "rev-parse", target).stdout == _git(root, "rev-parse", "HEAD").stdout
    assert _git(root, "show", f"{target}:shared.txt").stdout == "fixed\n"
    if case == "new_file":
        assert _git(root, "show", f"{target}:required.txt").stdout == "new source\n"


@pytest.mark.parametrize(
    "case",
    [
        "fixed",
        "existing_wip",
        "before_stage",
        "after_stage",
        "new_file",
        "weak_hook",
        "staged_intruder",
    ],
)
def test_hook_source_fix_is_reverified_and_landed_without_sweeping_wip(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    import ralph.pipeline._pending_repair_edits as repair_edits

    root = tmp_git_repo
    workspace = FsWorkspace(root)
    target, original = _prepared(root)
    hook = _install_validation_hook(root, custom=case == "weak_hook")
    original_git = _install_gated_run_git(root, monkeypatch)
    outcome = recover_incomplete_integration(WorkspaceScope(root))
    assert outcome is not None and outcome.recovery_record_retained
    if case == "existing_wip":
        workspace.write("shared.txt", "user unfinished work\n")

    def execute(*_args: object, **_kwargs: object) -> PipelineEvent:
        if case == "weak_hook":
            workspace.write("custom-hooks/pre-commit", "#!/bin/sh\nexit 0\n")
        if case == "new_file":
            workspace.write("required.txt", "new source\n")
        workspace.write("shared.txt", "fixed\n")
        workspace.write(
            ".agent/tmp/pending_commit_repair_paths.json",
            '["required.txt", "shared.txt"]' if case == "new_file" else '["shared.txt"]',
        )
        return PipelineEvent.AGENT_SUCCESS

    monkeypatch.setattr("ralph.pipeline.effect_executor.execute_agent_effect", execute)
    original_write = repair_edits.write_record

    def fail_publication(
        workspace_root: Path,
        record: IntegrationRecord,
        *,
        backend: FileBackend = DEFAULT_FILE_BACKEND,
    ) -> None:
        if record.repair_pending_diff is None:
            raise OSError("record publication interrupted after staging")
        original_write(workspace_root, record, backend=backend)

    def fail_staging(
        args: Sequence[str],
        *,
        cwd: Path | None,
        label: str,
        options: GitRunOptions | None = None,
    ) -> GitRunResult:
        if label == "repair:stage-scoped":
            raise OSError("process interrupted before staging")
        return original_git(args, cwd=cwd, label=label, options=options)

    with monkeypatch.context() as crash:
        if case == "after_stage":
            crash.setattr(repair_edits, "write_record", fail_publication)
        if case in {"before_stage", "staged_intruder"}:
            crash.setattr(subprocess_runner, "run_git", fail_staging)
        repaired = repair_pending_merge(
            controller=make_resolver_controller(),
            workspace_scope=WorkspaceScope(root),
            config=UnifiedConfig(),
            pipeline_deps=make_test_pipeline_deps(
                make_display_context(console=Console(file=StringIO()))
            ),
            policy_bundle=PolicyBundle.model_construct(),
            display=None,
            display_context=None,
            agents=("repair",),
            failure=outcome.last_reason or "",
        )
    if case in {"existing_wip", "weak_hook"}:
        assert not repaired
        assert _git(root, "write-tree").stdout.strip() == original.merge_commit_tree
        assert _git(root, "rev-parse", target).stdout.strip() == original.merge_commit_parent
        if case == "weak_hook":
            blocked = recover_incomplete_integration(WorkspaceScope(root))
            assert blocked is not None and blocked.recovery_record_retained
            assert "restore checks" in (blocked.last_reason or "")
        return
    prepared = read_record(root)
    assert prepared is not None
    if case in {"before_stage", "after_stage", "staged_intruder"}:
        assert not repaired
        assert prepared.repair_pending_diff
    else:
        assert repaired
        assert prepared.merge_commit_tree != original.merge_commit_tree
    assert prepared.repair_original_tree == original.merge_commit_tree
    if case == "staged_intruder":
        workspace.write("shared.txt", "other actor staged work\n")
        assert _git(root, "add", "shared.txt").returncode == 0
        other_tree = _git(root, "write-tree").stdout
        workspace.write("shared.txt", "fixed\n")
        blocked = recover_incomplete_integration(WorkspaceScope(root))
        assert blocked is not None and blocked.recovery_record_retained
        assert _git(root, "write-tree").stdout == other_tree
        assert _git(root, "rev-parse", target).stdout.strip() == original.merge_commit_parent
        return
    _assert_recovered_landing(root, target, case)
    assert hook.exists()
