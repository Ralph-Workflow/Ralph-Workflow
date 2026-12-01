from __future__ import annotations

import signal
from typing import TYPE_CHECKING

from ralph.process.session_orphan_reaper import reap_attempt_cgroup_leaks

if TYPE_CHECKING:
    from pathlib import Path

_PADDING = " ".join("0" for _ in range(17))
_RALPH = 500
_ATTEMPT_STARTED = 10_000


def _proc(root: Path, pid: int, ppid: int, started: int, env: dict[str, str] | None) -> None:
    entry = root / "proc" / str(pid)
    entry.mkdir(parents=True)
    if env is not None:
        (entry / "environ").write_bytes(
            b"".join(f"{k}={v}".encode() + b"\0" for k, v in env.items())
        )
    (entry / "stat").write_text(f"{pid} (proc) S {ppid} {_PADDING} {started} 0\n", encoding="utf-8")


def _run(tmp_path: Path) -> tuple[int, list[tuple[int, int]]]:
    pids = sorted(int(entry.name) for entry in (tmp_path / "proc").iterdir())
    cgroup_procs = tmp_path / "cgroup.procs"
    cgroup_procs.write_text("".join(f"{pid}\n" for pid in pids), encoding="utf-8")
    sent: list[tuple[int, int]] = []
    reaped = reap_attempt_cgroup_leaks(
        "agent-mine",
        started_after_ticks=_ATTEMPT_STARTED,
        owner_pid=_RALPH,
        cgroup_procs=cgroup_procs,
        proc_root=tmp_path / "proc",
        signal_fn=lambda pid, sig: sent.append((pid, sig)),
        alive_fn=lambda _pid: False,
        sleep=lambda _s: None,
    )
    return reaped, sent


def test_a_daemonized_process_the_attempt_left_behind_is_reaped_even_when_its_env_is_hidden(
    tmp_path: Path,
) -> None:
    _proc(tmp_path, 1, 0, 0, {})
    _proc(tmp_path, _RALPH, 1, 100, {"PATH": "/bin"})
    _proc(tmp_path, 600, _RALPH, 10_500, {"RALPH_PROCESS_SCOPE": "agent-mine"})
    _proc(tmp_path, 700, 1, 10_600, None)
    _proc(tmp_path, 701, 700, 10_601, None)
    _proc(tmp_path, 800, 1, 10_700, {"RALPH_PROCESS_SCOPE": "agent-mine"})

    reaped, sent = _run(tmp_path)

    assert reaped == 3
    assert sent == [(700, signal.SIGTERM), (701, signal.SIGTERM), (800, signal.SIGTERM)]


def test_detached_processes_that_are_not_this_attempts_are_left_alone(tmp_path: Path) -> None:
    _proc(tmp_path, 1, 0, 0, {})
    _proc(tmp_path, _RALPH, 1, 100, {"PATH": "/bin"})
    _proc(tmp_path, 900, 1, 50, None)
    _proc(tmp_path, 901, 1, 10_600, {"PATH": "/bin"})
    _proc(tmp_path, 902, 1, 10_600, {"RALPH_PROCESS_SCOPE": "agent-other"})
    _proc(tmp_path, 950, 1, 90, {"PATH": "/bin"})
    _proc(tmp_path, 951, 950, 10_800, None)

    reaped, sent = _run(tmp_path)

    assert reaped == 0
    assert sent == []
