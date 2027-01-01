from __future__ import annotations

import io
import itertools
import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools import ExecJobRegistry, handle_exec_wait
from ralph.mcp.tools.exec import handle_exec_command
from ralph.mcp.tools.unsafe_exec import handle_unsafe_exec
from ralph.process.manager import ProcessManager, ProcessManagerPolicy
from ralph.testing.fake_process import FakePsutil, ProcessState, ProcessStreams
from tests._fake_process_table import FIRST_FAKE_PID, no_other_processes
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot
from tests.test_exec_jobs import FakePsutilModule, FakeSamplerProc, _ControllableFakePopen

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ralph.mcp.tools.coordination import ToolResult
    from ralph.process.manager import SpawnOptions, SyncProcessLike

_BOUNDED = "ProcessExecBounded"
_UNBOUNDED = "ProcessExecUnbounded"
_FAILURE = b"FAIL: the last check names the failure\n"
_LONG = b"".join(b"line %06d\n" % i for i in range(20_000)) + _FAILURE
_MIDDLE = b"line 010000\n"

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_cleanup_spares_running_jobs_and_files_ralph_did_not_write": (
        "saved output older than 24 hours is now removed, so the 60 old files are dated within "
        "the last hours to test the limit of 40 files; only the running job's file stays in 1970"
    ),
}


def _registry(
    stdout: bytes = b"", stderr: bytes = b"", *, returncode: int | None = 2
) -> ExecJobRegistry:
    pids = itertools.count(FIRST_FAKE_PID)
    sampler_procs: dict[int, FakeSamplerProc] = {}

    def spawn(command: Sequence[str], opts: SpawnOptions) -> SyncProcessLike:
        pid = next(pids)
        sampler_procs[pid] = FakeSamplerProc(pid=pid)
        return _ControllableFakePopen(
            pid=pid,
            state=ProcessState(returncode=returncode),
            streams=ProcessStreams(stdout=io.BytesIO(stdout), stderr=io.BytesIO(stderr)),
        )

    return ExecJobRegistry(
        process_manager=ProcessManager(
            policy=ProcessManagerPolicy(default_grace_period_s=0.0),
            sync_process_factory=spawn,
            psutil=FakePsutil(),
            pids_with=no_other_processes,
        ),
        psutil_module=FakePsutilModule(sampler_procs),
        auto_register_runtime_hooks=False,
        background_sampler=returncode is not None,
    )


def _text(result: ToolResult) -> str:
    return str(getattr(result.content[0], "text", ""))


def _files(root: Path) -> list[Path]:
    return sorted((root / ".agent" / "tmp").glob("ralph-exec-*.txt"))


def _read_all(registry: ExecJobRegistry, job_id: str) -> None:
    while True:
        output = registry.wait(job_id, wait_ms=5, capability=_BOUNDED).output
        if output["stdout_bytes"] == len(_LONG):
            return


def _exec(root: Path, registry: ExecJobRegistry, **params: object) -> ToolResult:
    return handle_exec_command(
        MockSession({_BOUNDED}),
        MockWorkspaceRoot(root),
        {"command": "make verify", **params},
        registry=registry,
    )


def _unsafe_exec(root: Path, registry: ExecJobRegistry) -> ToolResult:
    return handle_unsafe_exec(
        MockSession({_UNBOUNDED}),
        MockWorkspaceRoot(root),
        {"command": "make verify"},
        registry=registry,
    )


@pytest.mark.parametrize("run", [_exec, _unsafe_exec])
def test_the_named_file_holds_every_byte(
    run: Callable[[Path, ExecJobRegistry], ToolResult], tmp_path: Path
) -> None:
    text = _text(run(tmp_path, _registry(stderr=_LONG)))

    (file,) = _files(tmp_path)
    assert file.read_bytes() == _LONG
    assert str(file) in text
    assert f"{len(_LONG)} bytes" in text
    assert "Complete stderr" in text


@pytest.mark.parametrize("output_format", ["raw", "summary"])
def test_a_search_without_a_match_and_long_output_is_no_error(
    output_format: str, tmp_path: Path
) -> None:
    counts = b"".join(b"src/%06d.py:0\n" % i for i in range(20_000))
    result = _exec(
        tmp_path,
        _registry(stdout=counts, returncode=1),
        command="grep -rc needle src",
        format=output_format,
    )

    assert not result.is_error
    assert "Exit code: 1 (no match)" in _text(result)


def test_the_reply_shows_start_and_end_of_both_streams(tmp_path: Path) -> None:
    noise = _LONG.replace(b"line", b"note")
    text = _text(_exec(tmp_path, _registry(stdout=_LONG, stderr=noise)))

    assert text.count(_FAILURE.decode()) == 2
    for start in ("line 000000", "note 000000", "Exit code: 2"):
        assert start in text
    assert _MIDDLE.decode() not in text
    assert len(text) < 40_000
    assert [file.read_bytes() for file in _files(tmp_path)].count(_LONG) == 1
    assert len(_files(tmp_path)) == 2


def test_a_short_stream_beside_a_long_one_is_shown_whole(tmp_path: Path) -> None:
    text = _text(_exec(tmp_path, _registry(stdout=b"all of it\n", stderr=_LONG)))

    assert "all of it\n" in text
    assert len(_files(tmp_path)) == 1


def test_a_medium_stream_beside_a_long_one_gets_its_own_file(tmp_path: Path) -> None:
    medium = _LONG[-100_000:]
    _exec(tmp_path, _registry(stdout=medium, stderr=_LONG))

    assert medium in [file.read_bytes() for file in _files(tmp_path)]


def test_the_summary_names_the_same_files(tmp_path: Path) -> None:
    summary = json.loads(
        _text(_exec(tmp_path, _registry(stdout=b"short\n", stderr=_LONG), format="summary"))
    )

    (file,) = _files(tmp_path)
    assert summary["stderr_spill_path"] == str(file)
    assert summary["stderr_resource_id"] == f"ralph://exec/{file.name}"
    assert summary["stdout_spill_path"] is None
    assert summary["stderr_bytes"] == len(_LONG)
    assert "short\n" in summary["preview"]


def test_polling_a_running_job_reuses_one_file_inside_the_workspace(tmp_path: Path) -> None:
    registry = _registry(stdout=_LONG, returncode=None)
    session = MockSession({_BOUNDED})
    job_id = registry.start(["make"], capability=_BOUNDED, spill_dir=tmp_path / ".agent" / "tmp")
    _read_all(registry, job_id)
    results = [
        handle_exec_wait(
            session,
            MockWorkspaceRoot(tmp_path),
            {"job_id": job_id, "wait_ms": 1},
            registry=registry,
        )
        for _ in range(3)
    ]
    payload = _text(results[-1])
    (file,) = _files(tmp_path)
    assert file.name in payload
    assert "so far" in payload
    assert "names the failure" in payload
    assert "line 010000" not in payload
    assert len(payload) < 40_000
    registry.cancel(job_id, capability=_BOUNDED)
    assert file.read_bytes() == _LONG


def test_a_killed_job_reports_the_end_of_both_streams(tmp_path: Path) -> None:
    registry = _registry(stdout=_LONG, stderr=b"the reason\n", returncode=None)
    job_id = registry.start(["make"], capability=_BOUNDED, spill_dir=tmp_path / ".agent" / "tmp")
    _read_all(registry, job_id)
    registry.shutdown_all()
    text = _text(
        handle_exec_wait(
            MockSession({_BOUNDED}),
            MockWorkspaceRoot(tmp_path),
            {"job_id": job_id},
            registry=registry,
        )
    )

    assert "names the failure" in text
    assert "the reason" in text
    assert str(_files(tmp_path)[0]) in text


def test_cleanup_spares_running_jobs_and_files_ralph_did_not_write(tmp_path: Path) -> None:
    folder = tmp_path / ".agent" / "tmp"
    folder.mkdir(parents=True)
    foreign = folder / "notes.txt"
    foreign.write_text("mine", encoding="utf-8")
    old = [folder / f"ralph-exec-{number}.txt" for number in range(60)]
    an_hour_ago = time.time() - 3600
    for age, file in enumerate(old):
        file.write_bytes(b"old")
        os.utime(file, (an_hour_ago - age, an_hour_ago - age))
    running = _registry(stdout=_LONG, returncode=None)
    job_id = running.start(["make"], capability=_BOUNDED, spill_dir=folder)
    _read_all(running, job_id)
    (live,) = set(_files(tmp_path)) - set(old)
    os.utime(live, (1, 1))

    _exec(tmp_path, _registry(stdout=_LONG))

    left = _files(tmp_path)
    assert live in left
    assert foreign.exists()
    assert len(left) == 40
    running.cancel(job_id, capability=_BOUNDED)
    assert live.read_bytes() == _LONG


def test_only_output_older_than_a_day_that_nobody_writes_is_removed(tmp_path: Path) -> None:
    folder = tmp_path / ".agent" / "tmp"
    running = _registry(stdout=_LONG, returncode=None)
    job_id = running.start(["make"], capability=_BOUNDED, spill_dir=folder)
    _read_all(running, job_id)
    (live,) = _files(tmp_path)
    os.utime(live, (1, 1))
    ages = {"ralph-exec-old.txt": 25, "ralph-exec-older.txt": 26, "ralph-exec-recent.txt": 23}
    for name, hours in ages.items():
        (folder / name).write_bytes(b"saved")
        written = time.time() - hours * 3600
        os.utime(folder / name, (written, written))

    _exec(tmp_path, _registry(stdout=_LONG))

    left = {file.name for file in _files(tmp_path)}
    assert left & {live.name, *ages} == {live.name, "ralph-exec-recent.txt"}
    running.cancel(job_id, capability=_BOUNDED)
