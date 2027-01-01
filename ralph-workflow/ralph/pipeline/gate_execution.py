from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import Final

from git import GitError
from loguru import logger

from ralph.agents.invoke.agent_temp_dir import contained_run_env, private_agent_tmpdir
from ralph.executor.process import ProcessExecutionError, ProcessRunOptions, run_process
from ralph.git.git_command_queue import WorktreeLeaseHolder, end_agent_lease, try_acquire_lease
from ralph.pipeline.cpu_pressure import CpuPressure
from ralph.pipeline.memory_stall import start_memory_meter
from ralph.pipeline.publication_gate_run import PublicationGateRun
from ralph.pipeline.publication_gate_slots import publication_gate_slot
from ralph.process.session_orphan_reaper import reaped_process_scope

GateRunner = Callable[[str, Path, float], PublicationGateRun]
_TIMEOUT_EXIT_CODE: Final[int] = 124
_LEASE_RETRY_ATTEMPTS: Final[int] = 30
_LEASE_RETRY_SECONDS: Final[float] = 1.0


@contextmanager
def checkout_lease(root: Path) -> Iterator[None]:
    lease = None
    for attempt in range(_LEASE_RETRY_ATTEMPTS):
        try:
            lease = try_acquire_lease(root, holder=WorktreeLeaseHolder(name="publication-gate"))
        except (GitError, OSError, RuntimeError, ValueError, KeyError):
            break
        if lease is not None:
            break
        if attempt + 1 < _LEASE_RETRY_ATTEMPTS:
            threading.Event().wait(_LEASE_RETRY_SECONDS)
    else:
        logger.info(
            "Publication gate runs without the checkout lease: another mutation of {} held it",
            root,
        )
    try:
        yield
    finally:
        if lease is not None:
            with suppress(OSError, RuntimeError, ValueError, KeyError):
                end_agent_lease(lease)


def run_declared_gate(
    command: str, root: Path, timeout_seconds: float, runner: GateRunner | None
) -> PublicationGateRun | None:
    if runner is not None:
        return runner(command, root, timeout_seconds)
    with publication_gate_slot() as acquired:
        if not acquired:
            return None
        return _run_gate_command(command, root, timeout_seconds)


def _run_gate_command(command: str, cwd: Path, timeout_seconds: float) -> PublicationGateRun:
    started, pressure, memory_stall = time.monotonic(), CpuPressure(), start_memory_meter()
    run = _run_gate_process(command, cwd, timeout_seconds)
    elapsed = time.monotonic() - started
    return replace(
        run,
        elapsed_seconds=elapsed,
        cpu_pressure_percent=pressure.percent(),
        memory_stall=memory_stall(),
    )


def _run_gate_process(command: str, cwd: Path, timeout_seconds: float) -> PublicationGateRun:
    with (
        private_agent_tmpdir() as tmpdir,
        reaped_process_scope("gate", owner_pid=os.getpid()) as scope_env,
    ):
        env = {**scope_env, **contained_run_env(tmpdir)}
        try:
            result = run_process(
                "sh",
                ("-c", f"exec 2>&1\n{command}"),
                options=ProcessRunOptions(
                    cwd=cwd, env=env, timeout=timeout_seconds, label="publication-gate"
                ),
            )
        except ProcessExecutionError as exc:
            return PublicationGateRun(
                exit_code=_TIMEOUT_EXIT_CODE,
                output=f"{exc.stdout}{exc.stderr}\n{exc}".lstrip("\n"),
                timed_out=True,
            )
    return PublicationGateRun(
        exit_code=result.returncode,
        output=f"{result.stdout}{result.stderr}",
        timed_out=result.returncode == _TIMEOUT_EXIT_CODE,
    )
