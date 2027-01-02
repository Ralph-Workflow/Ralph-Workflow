from __future__ import annotations

import json
import shlex
import subprocess
from collections.abc import Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ralph._typed_attrs import read_attr
from ralph.agents.invoke.agent_temp_dir import private_agent_tmpdir
from ralph.mcp.server.exec_sse_streaming import get_current_progress_subscription
from ralph.mcp.tools._exec_child_env import exec_child_env
from ralph.mcp.tools._exec_completed_process import _CompletedProcessAdapter, result_head
from ralph.mcp.tools._exec_directory import ExecDirectory, exec_directory
from ralph.mcp.tools._exec_execution_error import ExecutionError
from ralph.mcp.tools._exec_git_verbs import refused_git_command
from ralph.mcp.tools._exec_heredoc import heredoc_text_segments, separate_heredoc_text
from ralph.mcp.tools._exec_job_limit import limit_kill_lines, parse_exec_max_runtime
from ralph.mcp.tools._exec_job_output import job_snapshot_payload
from ralph.mcp.tools._exec_job_text import stopped_background_note
from ralph.mcp.tools._exec_job_tools import get_exec_job_registry
from ralph.mcp.tools._exec_jobs import (
    ExecJobError,
    ExecJobRegistry,
    JobSnapshot,
    serialize_liveness_verdict,
)
from ralph.mcp.tools._exec_output_spill import SPILL_OUTPUT_LIMIT_BYTES, format_or_spill
from ralph.mcp.tools._exec_params import ExecParams
from ralph.mcp.tools._exec_run_deps import CwdProvider, ExecRunDeps, build_effective_exec_deps
from ralph.mcp.tools._exec_safety import (
    _command_key,
    apply_exec_policy,
    check_beside_version_control,
    check_command,
    check_container_escape,
    check_destructive_system,
    check_multi_file_operation,
    check_network_exfiltration,
    check_privilege_escalation,
    refuse_denied_parts,
)
from ralph.mcp.tools._exec_shell_builtins import builtin_hint, lookup_shell_source, uses_variable
from ralph.mcp.tools._exec_stringified_argv import decode_stringified_argv, require_strings
from ralph.mcp.tools._exec_substitutions import (
    readings_of,
    shell_text,
    substituted_scripts,
    words_after_shell_syntax,
)
from ralph.mcp.tools._exec_vcs_scanner import (
    _GIT_BLOCKED_SUBCOMMANDS,
    _VCS_COMMANDS,
    RUNS_ANOTHER_COMMAND,
    check_version_control,
    exec_usage_hints,
    find_vcs_usage_in_scripts,
    mask_search_patterns,
    prepare_shell_text_for_policy,
    search_found_nothing,
)
from ralph.mcp.tools.client_tool_names import client_tool_name
from ralph.mcp.tools.coordination import (
    CapabilityDeniedError,
    CoordinationSessionLike,
    InvalidParamsError,
    ToolContent,
    ToolResult,
    require_capability,
)
from ralph.mcp.tools.names import EXEC_TOOL
from ralph.pipeline.gate_slot_runner import gate_slot_command
from ralph.pipeline.publication_gate import declared_publication_gate
from ralph.process.manager import (
    DeadlineTimeoutExpired,
    ProcessTerminationIssuer,
    SpawnOptions,
    get_process_manager,
)
from ralph.process.manager._managed_process_output_limit_exceeded_error import (
    ManagedProcessOutputLimitExceededError,
)
from ralph.timeout_defaults import (
    EXEC_DEFAULT_TIMEOUT_MS,
    EXEC_MAX_TIMEOUT_MS,
    EXEC_SLOT_WAIT_MS,
    EXEC_SOFT_REPLY_BUDGET_MS,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.process.manager import ProcessManager

PROCESS_EXEC_BOUNDED_CAPABILITY = "ProcessExecBounded"
DEFAULT_TIMEOUT_MS = EXEC_DEFAULT_TIMEOUT_MS
CompletedProcessAdapter = _CompletedProcessAdapter
_TIMEOUT_NOTE_THRESHOLD_MS = 60_000
_TIMEOUT_PARTIAL_OUTPUT_LIMIT_BYTES = 16 * 1024
_EXEC_USAGE_EXAMPLES = (
    'Examples: {"command": "python -m pytest"}, '
    '{"command": ["python", "-m", "pytest"]}, '
    '{"argv": ["python", "-m", "pytest"]}.'
)

_GIVEN_TWICE_NOTE = (
    "Note: the whole command was in `command` and again in `args`. It runs only once. `args` "
    "takes only what is missing in `command`; leave it out if nothing is."
)

_SHELL_OPERATOR_CHARS = frozenset("|&;<>\n")
_REDIRECTION_CHARS = frozenset("<>")


@runtime_checkable
class WorkspaceWithRoot(Protocol):
    @property
    def root(self) -> Path: ...


def _reject_nul_params(params: Mapping[str, object]) -> None:
    for name, value in params.items():
        items: list[object] = list(value) if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, str) and "\x00" in item:
                raise InvalidParamsError(
                    f"`{client_tool_name(EXEC_TOOL)}` rejects an embedded NUL in {name!r}: {item!r}"
                )


def parse_exec_params(params: Mapping[str, object]) -> ExecParams:
    params = decode_stringified_argv(params)
    _reject_nul_params(params)
    if _is_given_twice(params):
        params = {name: value for name, value in params.items() if name != "args"}
    _refuse_two_commands(params)
    timeout_ms = parse_exec_timeout(params)
    max_runtime_ms = parse_exec_max_runtime(params)

    shell_source = _shell_command_source(params)
    if shell_source is not None:
        segments = _shell_command_segments(shell_source)
        first = segments[0] if segments else ("", [])
        return ExecParams(
            command=first[0],
            args=first[1],
            timeout_ms=timeout_ms,
            shell_command=shell_source,
            max_runtime_ms=max_runtime_ms,
        )

    command_tokens = _parse_exec_command_tokens(params)
    args = _parse_exec_args(params.get("args"))
    command = command_tokens[0] if command_tokens else ""
    merged_args = [*command_tokens[1:], *args]
    lookup_source = lookup_shell_source([command, *merged_args])
    return ExecParams(
        command=command,
        args=merged_args,
        timeout_ms=timeout_ms,
        shell_command=lookup_source,
        max_runtime_ms=max_runtime_ms,
    )


def _is_given_twice(params: Mapping[str, object]) -> bool:
    try:
        decoded = decode_stringified_argv(params)
        words = _parse_exec_command_tokens(decoded)
        args = _parse_exec_args(decoded.get("args"))
    except InvalidParamsError:
        return False
    line = _shell_source_text(decoded.get("command"), decoded.get("argv"))
    as_written = words if line is None else _shell_lexer(line.strip(), punctuation_chars=False)
    return len(args) > 1 and args in (words, list(as_written))


def _refuse_two_commands(params: Mapping[str, object]) -> None:
    args = _parse_exec_args(params.get("args"))
    if shell_text(args) is None or shell_text(_parse_exec_command_tokens(params)) is None:
        return
    raise InvalidParamsError(
        "Nothing ran: `command` and `args` hold two different commands. Send them as two calls, "
        "each with its whole command in `command` and without `args`."
    )


def parse_exec_timeout(params: Mapping[str, object]) -> int:
    timeout_value = params.get("timeout_ms", DEFAULT_TIMEOUT_MS)
    timeout_ms = (
        timeout_value
        if isinstance(timeout_value, int) and timeout_value > 0
        else DEFAULT_TIMEOUT_MS
    )
    return min(timeout_ms, EXEC_MAX_TIMEOUT_MS)


def _shell_source_text(command_value: object, argv_value: object) -> str | None:
    if isinstance(command_value, str):
        return command_value
    if command_value is None and isinstance(argv_value, str):
        return argv_value
    return None


def _shell_command_source(params: Mapping[str, object]) -> str | None:
    command_value = params.get("command")
    argv_value = params.get("argv")
    if isinstance(command_value, str):
        source = command_value
    elif command_value is None and isinstance(argv_value, str):
        source = argv_value
    else:
        return None
    stripped = source.strip()
    if uses_variable(stripped) or (
        _has_unquoted_shell_operator(stripped) or _starts_with_environment_assignment(stripped)
    ):
        explicit_args = _parse_exec_args(params.get("args"))
        return f"{stripped} {shlex.join(explicit_args)}" if explicit_args else stripped
    return None


def _is_environment_assignment(token: str) -> bool:
    name, separator, _value = token.partition("=")
    return bool(separator and name and name.isidentifier())


def _starts_with_environment_assignment(command: str) -> bool:
    tokens = _parse_shell_words(command, field_name="command")
    return bool(tokens and _is_environment_assignment(tokens[0]))


def _has_unquoted_shell_operator(command: str) -> bool:
    in_single = False
    in_double = False
    i = 0
    length = len(command)
    while i < length:
        c = command[i]
        if c == "\\" and i + 1 < length and not in_single:
            i += 2
            continue
        if c == "'" and not in_double:
            in_single = not in_single
        elif c == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double and c in _SHELL_OPERATOR_CHARS:
            return True
        i += 1
    return False


def _parse_exec_command_tokens(params: Mapping[str, object]) -> list[str]:
    command_value = params.get("command")
    if isinstance(command_value, str):
        return _parse_shell_words(command_value, field_name="command")
    if isinstance(command_value, list):
        return _coerce_argv_tokens(command_value, field_name="command")
    if command_value is not None:
        raise InvalidParamsError(
            "'command' must be a string or string array. " + _EXEC_USAGE_EXAMPLES
        )

    argv_value = params.get("argv")
    if isinstance(argv_value, str):
        return _parse_shell_words(argv_value, field_name="argv")
    if isinstance(argv_value, list):
        return _coerce_argv_tokens(argv_value, field_name="argv")
    if argv_value is not None:
        raise InvalidParamsError("'argv' must be a string or string array. " + _EXEC_USAGE_EXAMPLES)

    raise InvalidParamsError("Missing 'command' or 'argv' parameter. " + _EXEC_USAGE_EXAMPLES)


def _parse_exec_args(args_value: object) -> list[str]:
    if isinstance(args_value, list):
        return require_strings(args_value, field_name="args")
    if isinstance(args_value, str):
        return _parse_shell_words(args_value, field_name="args")
    return [] if args_value is None else require_strings([args_value], field_name="args")


def _coerce_argv_tokens(values: list[object], *, field_name: str) -> list[str]:
    tokens = require_strings(values, field_name=field_name)
    if not tokens:
        raise InvalidParamsError(f"{field_name} must include at least one string token")
    return tokens


def _parse_shell_words(value: str, *, field_name: str) -> list[str]:
    stripped = value.strip()
    if not stripped:
        return []

    try:
        tokens = list(_shell_lexer(stripped, punctuation_chars="|&;<>\n"))
    except ValueError as exc:
        raise InvalidParamsError(f"Malformed {field_name} value: {exc}") from exc

    return tokens


def _shell_lexer(text: str, *, punctuation_chars: str | bool) -> shlex.shlex:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=punctuation_chars)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    return lexer


def _is_operator_token(token: str) -> bool:
    return bool(token) and all(char in _SHELL_OPERATOR_CHARS for char in token)


def _shell_command_segments(command: str) -> list[tuple[str, list[str]]]:
    bodies: list[str] = []
    try:
        tokens = _parse_shell_words(prepare_shell_text_for_policy(command), field_name="command")
    except InvalidParamsError:
        separated = separate_heredoc_text(command)
        if separated is None:
            raise
        shell_text, bodies = separated
        tokens = _parse_shell_words(prepare_shell_text_for_policy(shell_text), field_name="command")
    segments: list[tuple[str, list[str]]] = []
    current: list[str] = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if _is_operator_token(token):
            if any(char in _REDIRECTION_CHARS for char in token):
                skip_next = not token.startswith("<<<")
                continue
            if current:
                segments.append((current[0], current[1:]))
                current = []
            continue
        if not current and _is_environment_assignment(token):
            continue
        current.append(token)
    if current:
        segments.append((current[0], current[1:]))
    segments.extend(heredoc_text_segments(bodies))
    return mask_search_patterns(command, segments)


def segments_the_shell_runs(command: str) -> list[tuple[str, list[str]]]:
    segments = _shell_command_segments(command)
    for script in substituted_scripts(command):
        try:
            segments += _shell_command_segments(script)
        except InvalidParamsError:
            segments += heredoc_text_segments([script])
    called = [words_after_shell_syntax([head, *args]) for head, args in segments]
    return segments + [(words[0], words[1:]) for words in called if words]


def _segments_in_shell_texts(
    segments: list[tuple[str, list[str]]],
) -> list[tuple[str, list[str]]]:
    found = list(segments)
    for head, args in found:
        words = [head, *args]
        start = next((at for at in range(len(words)) if shell_text(words[at:]) is not None), 0)
        text = shell_text(words[start:])
        if text is None or (start and head.rsplit("/", 1)[-1] not in RUNS_ANOTHER_COMMAND):
            continue
        for reading in readings_of(text):
            try:
                found += segments_the_shell_runs(reading)
            except InvalidParamsError:
                found += heredoc_text_segments([reading])
    return found[len(segments) :]


def _env_wrapped_segment(args: list[str]) -> tuple[str, list[str]] | None:
    expanded = _expand_env_split_options(args)
    if expanded is None:
        return None
    index = 0
    while index < len(expanded):
        arg = expanded[index]
        if _is_environment_assignment(arg):
            index += 1
            continue
        if arg == "--":
            index += 1
            while index < len(expanded) and _is_environment_assignment(expanded[index]):
                index += 1
            break
        if arg in {"-u", "--unset", "-C", "--chdir"}:
            if index + 1 >= len(expanded):
                return None
            index += 2
            continue
        if arg.startswith(("--unset=", "--chdir=")) or (
            arg.startswith(("-u", "-C")) and len(arg) > len("-u")
        ):
            index += 1
            continue
        if arg in {"-i", "--ignore-environment", "-0", "--null", "-v", "--debug"}:
            index += 1
            continue
        if arg.startswith("-"):
            return None
        break
    if index >= len(expanded):
        return None
    return expanded[index], expanded[index + 1 :]


def _expand_env_split_options(args: list[str]) -> list[str] | None:
    expanded = list(args)
    index = 0
    while index < len(expanded):
        arg = expanded[index]
        consumed = 0
        value: str | None = None
        if arg in {"-S", "--split-string"}:
            if index + 1 >= len(expanded):
                return None
            value, consumed = expanded[index + 1], 2
        elif arg.startswith("--split-string="):
            value, consumed = arg.partition("=")[2], 1
        elif arg.startswith("-S") and arg != "-S":
            value, consumed = arg[2:], 1
        if value is None:
            index += 1
            continue
        if any(operator in value for operator in ("\\", "$")):
            return None
        expanded[index : index + consumed] = _parse_shell_words(
            value, field_name="env --split-string"
        )
    return expanded


def _enforce_exec_policy(parsed: ExecParams, directory: ExecDirectory) -> str | None:
    segments = mask_search_patterns(None, [(parsed.command, parsed.args)])
    if parsed.shell_command is not None:
        segments = segments_the_shell_runs(parsed.shell_command)
    inspected: list[tuple[str, list[str]]] = []

    def check_part(
        command: str,
        args: list[str],
        check: Callable[[str, list[str]], str | None] = check_command,
    ) -> None:
        inspected.append((command, args))
        apply_exec_policy(command, args, check)
        while _command_key(command) == "env" and args:
            wrapped = _env_wrapped_segment(args)
            if wrapped is None:
                raise CapabilityDeniedError(
                    "Command 'env' denied by policy: unsupported wrapper arguments"
                )
            command, args = wrapped
            inspected.append((command, args))
            apply_exec_policy(command, args, check)

    refuse_denied_parts(segments, check_part)
    refuse_denied_parts(
        _segments_in_shell_texts(segments),
        partial(check_part, check=check_beside_version_control),
    )
    refused = refused_git_command(parsed.shell_command or [parsed.command, *parsed.args], directory)
    if refused is not None:
        raise CapabilityDeniedError(refused)
    script_hit = find_vcs_usage_in_scripts(inspected, directory.path)
    if script_hit is None:
        return None
    script, _word = script_hit
    return f"Warning: script '{script}' contains version-control commands"


def _workspace_root(workspace: object, *, cwd_provider: CwdProvider = Path.cwd) -> Path:
    if isinstance(workspace, Path):
        return workspace
    if isinstance(workspace, str):
        return Path(workspace)

    root_value: object | None = read_attr(workspace, "root", None)
    if isinstance(root_value, Path):
        return root_value
    if isinstance(root_value, str):
        return Path(root_value)
    return cwd_provider()


def requested_directory(
    workspace: object, params: Mapping[str, object], deps: ExecRunDeps | None
) -> ExecDirectory:
    provider = deps.cwd_provider if deps is not None else None
    root = _workspace_root(workspace, cwd_provider=provider or Path.cwd)
    return exec_directory(workspace, root, params)


def _with_gate_slot(command: list[str], directory: ExecDirectory) -> list[str]:
    for folder in {directory.root, directory.path}:
        command = gate_slot_command(command, declared_publication_gate(folder))
    return command


def resolve_spill_dir(workspace: object, deps: ExecRunDeps | None) -> Path:
    if deps is not None and deps.spill_dir is not None:
        return deps.spill_dir
    return _workspace_root(workspace) / ".agent" / "tmp"


def _child_env(cwd: Path, tmpdir: Path | None = None) -> dict[str, str]:
    return exec_child_env(cwd, tmpdir)


def run_command(
    command: str,
    args: list[str],
    workspace: object,
    timeout_ms: int,
    deps: ExecRunDeps | None = None,
) -> _CompletedProcessAdapter:
    resolved_deps = deps or ExecRunDeps()
    cwd_provider = resolved_deps.cwd_provider or Path.cwd
    cwd = _workspace_root(workspace, cwd_provider=cwd_provider)
    effective_timeout_ms = timeout_ms if timeout_ms > 0 else DEFAULT_TIMEOUT_MS
    timeout_seconds = effective_timeout_ms / 1000

    try:
        if resolved_deps.runner is not None:
            return resolved_deps.runner([command, *args], cwd, timeout_seconds)
        return _run_subprocess(
            [command, *args],
            cwd,
            timeout_seconds,
            resolved_deps.process_manager,
            on_output_chunk=resolved_deps.on_output_chunk,
        )
    except FileNotFoundError as exc:
        raise ExecutionError(f"Failed to execute '{command}': {exc}") from exc
    except PermissionError as exc:
        raise ExecutionError(f"Failed to execute '{command}': {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        timeout_cause = exc.timeout_cause if isinstance(exc, DeadlineTimeoutExpired) else None
        suggested = min(timeout_ms * 2, EXEC_MAX_TIMEOUT_MS) if timeout_ms > 0 else None
        if suggested is not None and suggested <= timeout_ms:
            suggested = None
        deadline_timeout_ms = EXEC_MAX_TIMEOUT_MS if timeout_cause == "hard_cap" else None
        raise ExecutionError(
            f"Failed to execute '{command}': timed out after {deadline_timeout_ms or timeout_ms}ms",
            timed_out=True,
            timeout_ms=timeout_ms,
            deadline_timeout_ms=deadline_timeout_ms,
            suggested_timeout_ms=suggested,
            timeout_cause=timeout_cause,
            partial_output=_timeout_partial_output(exc),
        ) from exc
    except OSError as exc:
        raise ExecutionError(f"Failed to execute '{command}': {exc}") from exc


_DEFAULT_RUN_COMMAND = run_command


def _run_subprocess(
    command: list[str],
    cwd: Path,
    timeout_seconds: float,
    pm: ProcessManager | None = None,
    on_output_chunk: Callable[[str], None] | None = None,
) -> _CompletedProcessAdapter:
    with private_agent_tmpdir() as tmpdir:
        return _run_subprocess_in(command, cwd, timeout_seconds, pm, on_output_chunk, tmpdir)


def _run_subprocess_in(
    command: list[str],
    cwd: Path,
    timeout_seconds: float,
    pm: ProcessManager | None,
    on_output_chunk: Callable[[str], None] | None,
    tmpdir: Path,
) -> _CompletedProcessAdapter:
    effective_pm = pm if pm is not None else get_process_manager()
    handle = effective_pm.spawn(
        command,
        SpawnOptions(
            cwd=str(cwd),
            env=_child_env(cwd, tmpdir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            label=f"mcp-exec:{command[0]}",
        ),
    )
    stdout: bytes | None = b""
    stderr: bytes | None = b""
    chunk_callback: Callable[[bytes], None] | None = None
    if on_output_chunk is not None:
        _str_callback = on_output_chunk

        def chunk_callback(raw: bytes) -> None:
            _str_callback(raw.decode("utf-8", errors="replace"))

    try:
        stdout, stderr = handle.communicate_and_cleanup(
            timeout=timeout_seconds,
            output_limit_bytes=SPILL_OUTPUT_LIMIT_BYTES,
            on_output_chunk=chunk_callback,
            hard_timeout=EXEC_MAX_TIMEOUT_MS / 1000,
        )
    except subprocess.TimeoutExpired:
        effective_pm.terminate(
            handle, grace_period_s=0, issuer=ProcessTerminationIssuer.TOOL_TIMEOUT
        )
        raise
    except ManagedProcessOutputLimitExceededError as exc:
        return _CompletedProcessAdapter(
            stdout=exc.stdout,
            stderr=exc.stderr,
            returncode=handle.returncode if handle.returncode is not None else -1,
            truncated=True,
        )
    finally:
        effective_pm.cleanup_orphans(handle)
    return _CompletedProcessAdapter(
        stdout=stdout or b"",
        stderr=stderr or b"",
        returncode=handle.returncode or 0,
    )


def _timeout_partial_output(exc: subprocess.TimeoutExpired) -> str | None:
    parts: list[str] = []
    for label, value in (("Stdout", exc.stdout), ("Stderr", exc.stderr)):
        text = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
        if text:
            parts.append(f"{label}:\n{text[-_TIMEOUT_PARTIAL_OUTPUT_LIMIT_BYTES:]}")
    return "\n\n".join(parts) or None


def _format_exec_error(exc: Exception) -> str:
    if isinstance(exc, ExecutionError):
        return str(exc)
    return f"Error: {exc}"


def format_exec_result(
    command: str,
    args: list[str],
    output: _CompletedProcessAdapter,
    timeout_ms: int,
    directory: str | None = None,
    *,
    found_nothing: bool = False,
) -> str:
    stdout = output.stdout.decode("utf-8", errors="replace")
    stderr = output.stderr.decode("utf-8", errors="replace")
    command_line = f"{command} {args!r}" if args else command
    head = result_head(command_line, directory, output.returncode, found_nothing=found_nothing)
    text = f"{head}\n\nStdout:\n{stdout}\n\nStderr:\n{stderr}"
    if 0 < timeout_ms < _TIMEOUT_NOTE_THRESHOLD_MS:
        text = f"{text}\n\nNote: This command had a {timeout_ms}ms timeout"
    return text


def handle_exec_command(
    session: CoordinationSessionLike,
    workspace: object,
    params: Mapping[str, object],
    deps: ExecRunDeps | None = None,
    *,
    registry: ExecJobRegistry | None = None,
) -> ToolResult:
    result = _run_exec_command(session, workspace, params, deps, registry=registry)
    if not _is_given_twice(params):
        return result
    return replace(result, content=[*result.content, ToolContent.text_content(_GIVEN_TWICE_NOTE)])


def _run_exec_command(
    session: CoordinationSessionLike,
    workspace: object,
    params: Mapping[str, object],
    deps: ExecRunDeps | None,
    *,
    registry: ExecJobRegistry | None,
) -> ToolResult:
    require_capability(session, PROCESS_EXEC_BOUNDED_CAPABILITY, "Command execution")
    parsed = parse_exec_params(params)
    background_note: str | None = None
    job_output: Mapping[str, object] | None = None
    directory = requested_directory(workspace, params, deps)
    script_warning = _enforce_exec_policy(parsed, directory)
    effective_deps = build_effective_exec_deps(session, deps)
    format_value = params.get("format", "raw") if isinstance(params, Mapping) else "raw"
    if not isinstance(format_value, str) or format_value not in {"raw", "summary"}:
        raise InvalidParamsError(f"Invalid format: {format_value!r}; expected 'raw' or 'summary'")
    summary = format_value == "summary"
    if parsed.shell_command is not None:
        run_argv0, run_args = "sh", ["-c", parsed.shell_command]
        hint_segments = _shell_command_segments(parsed.shell_command)
        display_cmd = parsed.shell_command
        display_args: list[str] = []
    else:
        run_argv0, run_args = parsed.command, parsed.args
        hint_segments = [(parsed.command, parsed.args)]
        display_cmd = parsed.command
        display_args = parsed.args

    if (
        effective_deps is not None and effective_deps.runner is not None
    ) or run_command is not _DEFAULT_RUN_COMMAND:
        try:
            output = run_command(
                run_argv0, run_args, directory.path, parsed.timeout_ms, deps=effective_deps
            )
        except ExecutionError as exc:
            if not exc.timed_out:
                raise
            return ToolResult(
                content=[ToolContent.text_content(str(exc))],
                is_error=True,
            )
    else:
        effective_registry = (
            registry
            if registry is not None
            else get_exec_job_registry(
                process_manager=effective_deps.process_manager if effective_deps else None,
            )
        )
        full_cmd = _with_gate_slot([run_argv0, *run_args], directory)
        failed = f"Failed to execute '{display_cmd}'{directory.suffix}"
        current_sub = get_current_progress_subscription()
        try:
            job_id = effective_registry.start(
                full_cmd,
                cwd=str(directory.path),
                workspace_root=str(directory.root),
                timeout_ms=parsed.timeout_ms,
                max_runtime_ms=parsed.max_runtime_ms,
                capability=PROCESS_EXEC_BOUNDED_CAPABILITY,
                progress=current_sub,
                slot_wait_ms=EXEC_SLOT_WAIT_MS,
                spill_dir=resolve_spill_dir(workspace, effective_deps),
            )
            res = effective_registry.wait(
                job_id,
                wait_ms=EXEC_SOFT_REPLY_BUDGET_MS,
                capability=PROCESS_EXEC_BOUNDED_CAPABILITY,
                progress=current_sub,
            )
        except ExecJobError as exc:
            hint = builtin_hint(run_argv0, exc.__cause__)
            raise ExecutionError(f"{failed}: {exc}{hint}") from exc
        except Exception as exc:
            raise ExecutionError(f"{failed}: {exc}") from exc

        if isinstance(res, JobSnapshot):
            return ToolResult(
                content=[ToolContent.json_content(job_snapshot_payload(res))],
                is_error=False,
            )

        if res.kill_cause is not None:
            verdict_dict = serialize_liveness_verdict(res.verdict)
            verdict_str = json.dumps(verdict_dict) if verdict_dict is not None else None
            kill_exc = ExecutionError(
                f"{failed}: job {res.job_id} terminated ({res.kill_cause})",
                timed_out=True,
                timeout_ms=parsed.timeout_ms,
                timeout_cause=res.kill_cause,
                elapsed_ms=int(res.elapsed_s * 1000),
                ceiling_ms=res.ceiling_ms,
                job_id=res.job_id,
                partial_output=str(res.output.get("preview", "")) or None,
                diagnostics=verdict_str,
                limit_lines=limit_kill_lines(res),
            )
            return ToolResult(
                content=[ToolContent.text_content(str(kill_exc))],
                is_error=True,
            )

        job_output = res.output
        output = _CompletedProcessAdapter.from_job(job_output, res.returncode)
        background_note = stopped_background_note(res)

    found_nothing = search_found_nothing(hint_segments, output.returncode, output.stderr)
    text = format_exec_result(
        display_cmd,
        display_args,
        output,
        parsed.timeout_ms,
        directory.label,
        found_nothing=found_nothing,
    )
    hints = exec_usage_hints(hint_segments, session)
    if script_warning is not None:
        hints.insert(0, script_warning)
    if background_note is not None:
        hints.insert(0, background_note)
    if hints:
        text = f"{text}\n\n" + "\n\n".join(hints)
    stdout_text = output.stdout.decode("utf-8", errors="replace")
    stderr_text = output.stderr.decode("utf-8", errors="replace")
    return format_or_spill(
        text,
        returncode=output.returncode,
        truncated=output.truncated,
        job_output=job_output,
        spill_dir=resolve_spill_dir(workspace, deps),
        summary=summary,
        found_nothing=found_nothing,
        stdout_text=stdout_text,
        stderr_text=stderr_text,
        exec_resource_resolver=read_attr(session, "exec_resource_resolver", None),
    )


__all__ = [
    "DEFAULT_TIMEOUT_MS",
    "PROCESS_EXEC_BOUNDED_CAPABILITY",
    "_GIT_BLOCKED_SUBCOMMANDS",
    "_VCS_COMMANDS",
    "ExecParams",
    "ExecRunDeps",
    "ExecutionError",
    "WorkspaceWithRoot",
    "_CompletedProcessAdapter",
    "_format_exec_error",
    "apply_exec_policy",
    "check_command",
    "check_container_escape",
    "check_destructive_system",
    "check_multi_file_operation",
    "check_network_exfiltration",
    "check_privilege_escalation",
    "check_version_control",
    "exec_usage_hints",
    "find_vcs_usage_in_scripts",
    "format_exec_result",
    "handle_exec_command",
    "parse_exec_params",
    "parse_exec_timeout",
    "requested_directory",
    "resolve_spill_dir",
    "run_command",
    "serialize_liveness_verdict",
]
