from __future__ import annotations

import contextlib
import importlib
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

from ralph.git._held_back_state import tree_config_for
from ralph.git.git_call_policy import GitCallClass, effective_terminate_grace_seconds
from ralph.git.git_run_result import GitRunResult
from ralph.process.manager import (
    ManagedProcess,
    ProcessTerminationIssuer,
    SpawnOptions,
    get_process_manager,
)
from ralph.process.manager._managed_process_output_limit_exceeded_error import (
    ManagedProcessOutputLimitExceededError,
)
from ralph.process.unmanaged_terminate import terminate_unmanaged
from ralph.timeout_defaults import GIT_SUBPROCESS_TIMEOUT_SECONDS

_GIT_BATCH_MODE_ENV: dict[str, str] = {
    "GIT_TERMINAL_PROMPT": "0",
    "GCM_INTERACTIVE": "Never",
    "GIT_EDITOR": ":",
    "GIT_SEQUENCE_EDITOR": ":",
    "GIT_PAGER": "cat",
    "EDITOR": ":",
    "VISUAL": ":",
    "LC_ALL": "C",
    "GIT_NO_REPLACE_OBJECTS": "1",
}

_UNREPORTED_RETURNCODE: int = -9

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path
    from typing import Protocol

    from ralph.process.unmanaged_terminate import TerminableProcessLike

    class _QueuedRunGit(Protocol):
        def __call__(
            self,
            args: Sequence[str],
            *,
            cwd: Path | None,
            label: str,
            options: GitRunOptions | None = None,
            call_class: GitCallClass | None = None,
        ) -> GitRunResult: ...

    class _PopenExitProtocol:
        def __exit__(
            self,
            exc_type: object,
            exc: object,
            tb: object,
        ) -> object: ...


_SCRUBBED_GIT_ENV_KEYS: frozenset[str] = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"}
)


def _build_spawn_env(
    caller_env: Mapping[str, str] | None,
) -> dict[str, str]:
    merged: dict[str, str] = {}
    for source in (os.environ, _GIT_BATCH_MODE_ENV):
        for key, value in source.items():
            if key in _SCRUBBED_GIT_ENV_KEYS:
                continue
            merged[key] = value
    if caller_env is not None:
        for key, value in caller_env.items():
            if key in _SCRUBBED_GIT_ENV_KEYS:
                continue
            merged[key] = value
    return merged


@dataclass(frozen=True)
class GitRunOptions:
    phase: str | None = None
    timeout: float | None = None
    env: Mapping[str, str] | None = None
    check: bool = False
    capture_output: bool = True
    text: bool = True
    undecodable: Literal["replace", "surrogateescape"] = "replace"
    output_limit_bytes: int | None = None
    input_data: str | bytes | None = None
    call_class: GitCallClass | None = None
    pass_fds: tuple[int, ...] = ()
    stdout_fd: int | None = None


def run_git(
    args: Sequence[str],
    *,
    cwd: Path | None,
    label: str,
    options: GitRunOptions | None = None,
    call_class: GitCallClass | None = None,
) -> GitRunResult:
    queued_mod = sys.modules.get("ralph.git.git_command_queue")
    if queued_mod is None:
        queued_mod = importlib.import_module("ralph.git.git_command_queue")
    queued_run_git = cast("_QueuedRunGit", queued_mod.route_run_git)

    return queued_run_git(
        args,
        cwd=cwd,
        label=label,
        options=options,
        call_class=call_class,
    )


def _terminate_spawned_proc(
    proc: ManagedProcess | TerminableProcessLike,
    *,
    grace_period_s: float,
    issuer: ProcessTerminationIssuer,
) -> None:
    if isinstance(proc, ManagedProcess):
        get_process_manager().terminate(proc, grace_period_s=grace_period_s, issuer=issuer)
    else:
        terminate_unmanaged(proc, grace_period_s=grace_period_s, issuer=issuer)


_HOOK_DISABLE_CONFIG: tuple[str, str] = ("-c", f"core.hooksPath={os.devnull}")
_ONLY_REAL_CHANGES_CONFIG: tuple[str, str] = ("-c", "diff.autoRefreshIndex=true")
_ALLOWED_HOOKS_PATH_VALUES: frozenset[str] = frozenset({os.devnull, "/dev/null"})
_FORBIDDEN_GIT_SUBCOMMANDS: frozenset[str] = frozenset({"hook"})


def _validate_and_disable_git_hooks(args: Sequence[str]) -> tuple[str, ...]:
    idx = 0
    total = len(args)
    subcommand: str | None = None
    while idx < total:
        arg = args[idx]
        if arg == "-c" and idx + 1 < total:
            config_entry = args[idx + 1]
            key, sep, value = config_entry.partition("=")
            if (
                sep
                and key.casefold() == "core.hookspath"
                and value not in _ALLOWED_HOOKS_PATH_VALUES
            ):
                msg = (
                    "Ralph Workflow forbids enabling repository git hooks via "
                    f"core.hooksPath={value!r}"
                )
                raise ValueError(msg)
            idx += 2
            continue
        if arg.startswith("-c"):
            config_entry = arg[2:]
            key, sep, value = config_entry.partition("=")
            if (
                sep
                and key.casefold() == "core.hookspath"
                and value not in _ALLOWED_HOOKS_PATH_VALUES
            ):
                msg = (
                    "Ralph Workflow forbids enabling repository git hooks via "
                    f"core.hooksPath={value!r}"
                )
                raise ValueError(msg)
            idx += 1
            continue
        if (
            arg in {"-C", "--git-dir", "--work-tree", "--namespace", "--config-env"}
            and idx + 1 < total
        ):
            idx += 2
            continue
        if arg.startswith("-"):
            idx += 1
            continue
        subcommand = arg
        if arg in _FORBIDDEN_GIT_SUBCOMMANDS:
            msg = f"Ralph Workflow forbids invoking git subcommand {arg!r}"
            raise ValueError(msg)
        break
    if subcommand in {"config", "rev-parse"}:
        return ("git", *args)
    return ("git", *_HOOK_DISABLE_CONFIG, *_ONLY_REAL_CHANGES_CONFIG, *args)


def _spawn_git(
    args: Sequence[str],
    *,
    cwd: Path | None,
    label: str,
    options: GitRunOptions | None = None,
) -> GitRunResult:
    effective_options = options or GitRunOptions()
    phase = effective_options.phase
    terminate_grace_seconds = effective_terminate_grace_seconds(effective_options.call_class)
    effective_label = f"phase:{phase}:git:{label}" if phase is not None else label
    cmd = _validate_and_disable_git_hooks((*tree_config_for(args, cwd), *args))
    effective_timeout = (
        effective_options.timeout
        if effective_options.timeout is not None
        else GIT_SUBPROCESS_TIMEOUT_SECONDS
    )
    input_data = (
        effective_options.input_data
        if isinstance(effective_options.input_data, bytes)
        else effective_options.input_data.encode("utf-8", errors="surrogateescape")
        if isinstance(effective_options.input_data, str)
        else None
    )
    spawn_env = _build_spawn_env(effective_options.env)
    proc = get_process_manager().spawn(
        cmd,
        SpawnOptions(
            cwd=str(cwd) if cwd else None,
            env=spawn_env,
            stdin=subprocess.PIPE
            if effective_options.input_data is not None
            else subprocess.DEVNULL,
            stdout=effective_options.stdout_fd
            if effective_options.stdout_fd is not None
            else subprocess.PIPE
            if effective_options.capture_output
            else None,
            stderr=subprocess.PIPE if effective_options.capture_output else None,
            label=effective_label,
            text=effective_options.text and input_data is None,
            pass_fds=effective_options.pass_fds,
        ),
    )
    try:
        if input_data is not None:
            raw_stdout, raw_stderr = proc.communicate_and_cleanup(
                input=input_data,
                timeout=effective_timeout,
                cleanup_grace_period_s=0.0,
                terminate_grace_period_s=terminate_grace_seconds,
                output_limit_bytes=effective_options.output_limit_bytes,
            )
        else:
            raw_stdout, raw_stderr = proc.communicate_and_cleanup(
                timeout=effective_timeout,
                cleanup_grace_period_s=0.0,
                terminate_grace_period_s=terminate_grace_seconds,
                output_limit_bytes=effective_options.output_limit_bytes,
            )
        with contextlib.suppress(Exception):
            proc.poll()
        with contextlib.suppress(Exception):
            proc.wait(timeout=0)
        with contextlib.suppress(Exception):
            get_process_manager().drain_completed()
    except subprocess.TimeoutExpired:
        _terminate_spawned_proc(
            proc,
            grace_period_s=terminate_grace_seconds,
            issuer=ProcessTerminationIssuer.GIT_TIMEOUT,
        )
        raise
    except ManagedProcessOutputLimitExceededError:
        _terminate_spawned_proc(
            proc,
            grace_period_s=terminate_grace_seconds,
            issuer=ProcessTerminationIssuer.OUTPUT_LIMIT,
        )
        raise
    except BaseException:
        with contextlib.suppress(Exception):
            _terminate_spawned_proc(
                proc,
                grace_period_s=terminate_grace_seconds,
                issuer=ProcessTerminationIssuer.OPERATOR,
            )
        raise
    finally:
        raw_proc_obj: object = proc._proc
        for stream in (proc.stdout, proc.stderr):
            if stream is None:
                continue
            with contextlib.suppress(Exception):
                stream.close()
        if hasattr(raw_proc_obj, "__exit__"):
            raw_proc = cast("_PopenExitProtocol", raw_proc_obj)
            with contextlib.suppress(Exception):
                raw_proc.__exit__(None, None, None)

    def _str(v: bytes | str | None) -> str:
        if v is None:
            return ""
        if isinstance(v, bytes):
            return v.decode(
                errors="strict" if effective_options.text else effective_options.undecodable
            )
        return v

    stdout = _str(raw_stdout)
    stderr = _str(raw_stderr)
    returncode = proc.returncode if proc.returncode is not None else _UNREPORTED_RETURNCODE

    if effective_options.check and returncode != 0:
        raise subprocess.CalledProcessError(returncode, list(cmd), stdout, stderr)

    return GitRunResult(args=cmd, returncode=returncode, stdout=stdout, stderr=stderr)


__all__ = ["GitRunOptions", "run_git"]
