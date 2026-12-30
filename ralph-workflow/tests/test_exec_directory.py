from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke.agent_scratch import SCRATCH_DIR_ENV, scratch_dir
from ralph.mcp.tools import ExecJobRegistry, handle_exec_wait
from ralph.mcp.tools.coordination import CapabilityDeniedError, InvalidParamsError
from ralph.mcp.tools.exec import (
    CompletedProcessAdapter,
    ExecRunDeps,
    ExecutionError,
    WorkspaceWithRoot,
    handle_exec_command,
)
from ralph.mcp.tools.unsafe_exec import handle_unsafe_exec
from ralph.process.manager import ProcessManager, ProcessManagerPolicy
from ralph.timeout_defaults import EXEC_MAX_RUNNING_JOBS, EXEC_SLOT_WAIT_MS
from ralph.workspace.fs import FsWorkspace
from tests.mock_session import MockSession
from tests.test_exec_jobs import _TestEnv

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from ralph.mcp.tools.coordination import ToolResult
    from ralph.process.manager import SpawnOptions, SyncProcessLike

    type Exec = Callable[..., ToolResult]

_SESSION = MockSession({"ProcessExecBounded", "ProcessExecUnbounded"})
_BOTH = pytest.mark.parametrize("run", [handle_exec_command, handle_unsafe_exec])


@pytest.fixture
def root(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    (workspace / "sub" / "deep").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    return workspace


class _Runner:
    def __init__(self) -> None:
        self.folders: list[Path] = []

    def __call__(
        self, _command: list[str], folder: Path, _timeout_s: float | None
    ) -> CompletedProcessAdapter:
        self.folders.append(folder)
        return CompletedProcessAdapter(stdout=b"", stderr=b"", returncode=0)


def _text(result: ToolResult) -> str:
    return str(result.content[0].text)


def _run_in(run: Exec, root: Path, cwd: object, command: str = "make") -> tuple[list[Path], str]:
    runner = _Runner()
    result = run(
        _SESSION,
        FsWorkspace(root),
        {"command": command, "cwd": cwd},
        deps=ExecRunDeps(runner=runner),
    )
    return runner.folders, _text(result)


@_BOTH
@pytest.mark.parametrize("cwd", ["sub/deep", "./sub/../sub/deep", "{root}/sub/deep", "link"])
def test_a_command_runs_in_the_folder_it_names(run: Exec, root: Path, cwd: str) -> None:
    (root / "link").symlink_to(root / "sub" / "deep")

    folders, text = _run_in(run, root, cwd.format(root=root))

    assert folders == [root / "sub" / "deep"]
    assert "Directory: sub/deep" in text


@_BOTH
@pytest.mark.parametrize("cwd", [None, "", ".", "{root}"])
def test_the_workspace_root_is_not_worth_a_mention(run: Exec, root: Path, cwd: str | None) -> None:
    folders, text = _run_in(run, root, cwd and cwd.format(root=root))

    assert folders == [root]
    assert "Directory:" not in text


@_BOTH
@pytest.mark.parametrize("cwd", ["..", "../elsewhere", "{root}/../elsewhere", "link", "/"])
def test_a_folder_outside_the_allowed_roots_is_refused(run: Exec, root: Path, cwd: str) -> None:
    (root / "link").symlink_to(root.parent / "elsewhere")

    with pytest.raises(InvalidParamsError) as caught:
        _run_in(run, root, cwd.format(root=root))

    assert f"allowed roots: {root}" in str(caught.value)


@_BOTH
def test_another_allowed_root_can_be_used(run: Exec, root: Path) -> None:
    other = root.parent / "elsewhere"
    runner = _Runner()

    result = run(
        _SESSION,
        FsWorkspace(root, allowed_roots=(root, other)),
        {"command": "make", "cwd": str(other)},
        deps=ExecRunDeps(runner=runner),
    )

    assert runner.folders == [other]
    assert f"Directory: {other}" in _text(result)


@_BOTH
@pytest.mark.parametrize(
    ("cwd", "said"),
    [
        ("missing", "does not exist"),
        ("file", "is not a directory"),
        (5, "must be a string"),
        ("a\0b", "NUL"),
    ],
)
def test_a_folder_that_cannot_be_used_is_named(
    run: Exec, root: Path, cwd: object, said: str
) -> None:
    (root / "file").write_text("")

    with pytest.raises(InvalidParamsError, match=said):
        _run_in(run, root, cwd)


@_BOTH
def test_a_script_is_looked_up_where_the_command_runs(run: Exec, root: Path) -> None:
    (root / "sub" / "publish.sh").write_text("git push\n")

    assert "contains version-control commands" in _run_in(run, root, "sub", "sh publish.sh")[1]
    assert "version-control" not in _run_in(run, root, "", "sh publish.sh")[1]


@_BOTH
@pytest.mark.parametrize("command", ["git push", "git branch new", "make && git -C .. push"])
def test_a_folder_does_not_open_a_denied_command(run: Exec, root: Path, command: str) -> None:
    with pytest.raises(CapabilityDeniedError):
        _run_in(run, root, "sub", command)


class _Spawn:
    def __init__(self) -> None:
        self.command: list[str] = []
        self.cwd: str | None = None
        self.env: dict[str, str] = {}

    def __call__(self, command: Sequence[str], options: SpawnOptions) -> SyncProcessLike:
        self.command = list(command)
        self.cwd = options.cwd
        self.env = dict(options.env or {})
        raise FileNotFoundError(2, "No such file or directory", command[0])


def _spawned(run: Exec, workspace: WorkspaceWithRoot, cwd: str) -> tuple[_Spawn, str]:
    spawn = _Spawn()
    registry = ExecJobRegistry(
        process_manager=ProcessManager(
            policy=ProcessManagerPolicy(default_grace_period_s=0.0), sync_process_factory=spawn
        ),
        auto_register_runtime_hooks=False,
        background_sampler=False,
    )
    with pytest.raises(ExecutionError) as caught:
        run(_SESSION, workspace, {"command": "bin/verify", "cwd": cwd}, registry=registry)
    return spawn, str(caught.value)


@_BOTH
def test_the_process_starts_in_the_folder_with_the_workspace_scratch(
    run: Exec, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(SCRATCH_DIR_ENV, raising=False)
    (root / ".agent").mkdir()

    spawn, said = _spawned(run, FsWorkspace(root), "sub")

    assert spawn.cwd == str(root / "sub")
    assert spawn.env["PWD"] == str(root / "sub")
    assert spawn.env[SCRATCH_DIR_ENV] == str(scratch_dir(root))
    assert "in sub" in said


def _declare_gate(folder: Path, command: str) -> None:
    policy = folder / "docs" / "ralph-workflow-policy"
    policy.mkdir(parents=True)
    (policy / "verification-policy.md").write_text(
        f"RALPH-FACT: authoritative_verify_command: {command}\n"
    )


@pytest.mark.parametrize("declared_in", [".", "sub"])
def test_a_gate_takes_its_host_slot_from_any_folder(root: Path, declared_in: str) -> None:
    _declare_gate(root / declared_in, "`bin/verify`")

    spawn, _ = _spawned(handle_exec_command, FsWorkspace(root), "sub")

    assert spawn.command[:3] == [sys.executable, "-m", "ralph.pipeline.gate_slot_runner"]


def test_a_detached_job_keeps_naming_its_folder(root: Path) -> None:
    env = _TestEnv()
    job_id = env.registry.start(
        ["make"], cwd=str(root / "sub"), workspace_root=str(root), capability="ProcessExecBounded"
    )
    waited = {"job_id": job_id, "wait_ms": 1}

    running = json.loads(_text(handle_exec_wait(_SESSION, None, waited, registry=env.registry)))
    next(iter(env.procs.values())).finish(0)
    env.registry.step_job(job_id)
    finished = json.loads(_text(handle_exec_wait(_SESSION, None, waited, registry=env.registry)))

    assert (running["running"], running["directory"]) == (True, "sub")
    assert (finished["running"], finished["directory"]) == (False, "sub")


def test_the_list_of_running_jobs_tells_their_folders_apart(root: Path) -> None:
    env = _TestEnv(slot_pause=lambda _seconds: env.clock.advance(EXEC_SLOT_WAIT_MS))
    for _ in range(EXEC_MAX_RUNNING_JOBS):
        env.registry.start(
            ["make"],
            cwd=str(root / "sub"),
            workspace_root=str(root),
            capability="ProcessExecBounded",
        )

    with pytest.raises(ExecutionError, match=r"make \(in sub\)"):
        handle_exec_command(_SESSION, FsWorkspace(root), {"command": "make"}, registry=env.registry)
