from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest
from loguru import logger

from ralph.agents.invoke import BuildCommandOptions, build_command
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.mcp.tools.names import CALLER_MARK, PHASE_ENDING_TOOLS, claude_tool_name
from ralph.mcp.transport import claude_caller_plugin
from tests._support.typed_accessors import must_mapping

_ENDPOINT = "http://127.0.0.1:9999/mcp"
_OPTION = "--plugin-dir"


@pytest.fixture(autouse=True)
def _a_claude_that_knows_the_option(monkeypatch: pytest.MonkeyPatch) -> None:
    _claude_says(monkeypatch, "2.1.76 (Claude Code)")


def _claude_says(monkeypatch: pytest.MonkeyPatch, version: str | None) -> list[str]:
    asked: list[str] = []

    def _read(program: str) -> str | None:
        asked.append(program)
        return version

    monkeypatch.setattr(claude_caller_plugin, "claude_version_reader", _read)
    return asked


def _stub_claude(folder: Path, version: str, code: int = 0) -> Path:
    program = folder / "claude"
    program.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = --version ]; then echo asked >> "{folder}/asked"; echo "{version}"; exit {code}; fi\n'
        'case "$*" in *--plugin-dir*) echo "error: unknown option" >&2; exit 1;; esac\n',
        encoding="utf-8",
    )
    program.chmod(0o755)
    return program


def _command(
    tmp_path: Path, transport: AgentTransport, cmd: str, endpoint: str | None
) -> list[str]:
    (tmp_path / "PROMPT.md").write_text("work", encoding="utf-8")
    return build_command(
        AgentConfig(cmd=cmd, transport=transport),
        "PROMPT.md",
        options=BuildCommandOptions(mcp_endpoint=endpoint, workspace_path=tmp_path),
    )


def _plugin(tmp_path: Path) -> Path:
    command = _command(tmp_path, AgentTransport.CLAUDE, "claude -p", _ENDPOINT)
    return Path(command[command.index("--plugin-dir") + 1])


def _hook(tmp_path: Path) -> tuple[re.Pattern[str], str]:
    text = (_plugin(tmp_path) / "hooks" / "hooks.json").read_text(encoding="utf-8")
    before_a_tool = must_mapping(must_mapping(json.loads(text))["hooks"])["PreToolUse"]
    assert isinstance(before_a_tool, list)
    [entry] = before_a_tool
    [hook] = must_mapping(entry)["hooks"]
    return re.compile(str(must_mapping(entry)["matcher"])), str(must_mapping(hook)["command"])


@pytest.mark.parametrize(
    ("transport", "cmd"),
    [
        (AgentTransport.CLAUDE, "claude -p"),
        (AgentTransport.CLAUDE, "ccs work -p"),
        (AgentTransport.CLAUDE_INTERACTIVE, "claude"),
    ],
)
def test_claude_is_given_the_caller_plugin_before_the_prompt(
    tmp_path: Path, transport: AgentTransport, cmd: str
) -> None:
    command = _command(tmp_path, transport, cmd, _ENDPOINT)

    place = command.index("--plugin-dir")
    plugin = Path(command[place + 1])
    manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert place < command.index("--")
    assert must_mapping(manifest)["name"]


def test_claude_without_ralphs_tools_is_given_no_plugin(tmp_path: Path) -> None:
    assert "--plugin-dir" not in _command(tmp_path, AgentTransport.CLAUDE, "claude -p", None)


def test_claude_still_starts_when_the_plugin_cannot_be_written(tmp_path: Path) -> None:
    (tmp_path / ".agent").write_text("in the way", encoding="utf-8")

    command = _command(tmp_path, AgentTransport.CLAUDE, "claude -p", _ENDPOINT)

    assert "--plugin-dir" not in command
    assert "--mcp-config" in command


@pytest.mark.parametrize(
    ("program", "version", "reason"),
    [
        ("claude", "2.1.75 (Claude Code)", "claude` is version 2.1.75, and this needs 2.1.76"),
        ("claude", "2.0.99 (Claude Code)", "claude` is version 2.0.99, and this needs 2.1.76"),
        ("claude", None, "claude --version` gave no clear answer"),
        ("claude", "9.9.9 (Another Tool)", "claude --version` gave no clear answer"),
        ("own-wrapper", "2.1.76 (Claude Code)", "own-wrapper` starts"),
    ],
)
def test_a_claude_that_may_not_know_the_option_starts_without_it_and_says_so_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    program: str,
    version: str | None,
    reason: str,
) -> None:
    _claude_says(monkeypatch, version)
    started = shlex.quote(str(tmp_path / str(version) / program))
    said: list[str] = []
    sink = logger.add(said.append, level="INFO", format="{level} {message}")

    try:
        commands = [
            _command(tmp_path, AgentTransport.CLAUDE, f"{started} -p", _ENDPOINT) for _ in range(2)
        ]
    finally:
        logger.remove(sink)

    assert all(_OPTION not in command and "--mcp-config" in command for command in commands)
    [line] = [line for line in said if "caller plugin" in line]
    assert line.startswith("INFO ")
    assert reason in line


def test_ccs_is_judged_by_the_claude_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _claude_says(monkeypatch, "2.1.76 (Claude Code)")
    monkeypatch.delenv("CCS_CLAUDE_PATH", raising=False)
    from_path = _command(tmp_path, AgentTransport.CLAUDE, "ccs work -p", _ENDPOINT)
    own = _stub_claude(tmp_path, "2.1.76 (Claude Code)")
    monkeypatch.setenv("CCS_CLAUDE_PATH", str(own))
    from_setting = _command(tmp_path, AgentTransport.CLAUDE, "ccs work -p", _ENDPOINT)

    assert _OPTION in from_path
    assert _OPTION in from_setting
    assert asked == ["claude", str(own)]


@pytest.mark.parametrize(
    "chosen", ["~/claude", "$HOME/claude", "claude", "{folder}/gone", "{folder}/$X"]
)
def test_ccs_starts_without_the_plugin_when_its_claude_is_not_certain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chosen: str
) -> None:
    asked = _claude_says(monkeypatch, "2.1.76 (Claude Code)")
    for name in ("claude", "$X"):
        (tmp_path / name).write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CCS_CLAUDE_PATH", chosen.format(folder=tmp_path))

    assert _OPTION not in _command(tmp_path, AgentTransport.CLAUDE, "ccs work -p", _ENDPOINT)
    assert asked == []


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_an_old_claude_still_runs_and_is_asked_again_only_after_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        claude_caller_plugin, "claude_version_reader", claude_caller_plugin.read_claude_version
    )
    old, new = tmp_path / "2.0.50", tmp_path / "2.1.90"
    program = tmp_path / "claude"
    for folder in (old, new):
        folder.mkdir()
        os.utime(_stub_claude(folder, f"{folder.name} (Claude Code)"), (1, 1))
    program.symlink_to(old / "claude")

    first, second = (
        _command(tmp_path, AgentTransport.CLAUDE, f"{program} -p", _ENDPOINT) for _ in range(2)
    )
    ran = subprocess.run(first, capture_output=True, timeout=10, check=False)

    assert ran.returncode == 0, ran.stderr
    assert _OPTION not in second
    assert (old / "asked").read_text(encoding="utf-8") == "asked\n"

    program.unlink()
    program.symlink_to(new / "claude")

    assert _OPTION in _command(tmp_path, AgentTransport.CLAUDE, f"{program} -p", _ENDPOINT)


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_claude_replaced_in_place_is_asked_again(tmp_path: Path) -> None:
    answers = []
    for modified, version in enumerate(("2.1.358", "2.0.5", "2.1.9", "2.1.9")):
        program = _stub_claude(tmp_path, f"{version} (Claude Code)")
        os.utime(program, (min(modified, 2), min(modified, 2)))
        answers.append(claude_caller_plugin.read_claude_version(str(program)))

    assert answers == [f"{v} (Claude Code)" for v in ("2.1.358", "2.0.5", "2.1.9", "2.1.9")]
    assert (tmp_path / "asked").read_text(encoding="utf-8").count("asked") == 3


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_failed_question_for_the_version_is_no_answer_and_is_asked_again(tmp_path: Path) -> None:
    program = str(_stub_claude(tmp_path, "2.1.358 (Claude Code)", code=1))

    answers = [claude_caller_plugin.read_claude_version(program) for _ in range(2)]

    assert answers == [None, None]
    assert (tmp_path / "asked").read_text(encoding="utf-8").count("asked") == 2


def test_only_calls_that_can_end_a_phase_are_marked(tmp_path: Path) -> None:
    matcher, _ = _hook(tmp_path)

    assert all(matcher.fullmatch(claude_tool_name(tool)) for tool in PHASE_ENDING_TOOLS)
    assert not matcher.fullmatch(claude_tool_name("read_file"))
    assert not matcher.fullmatch("mcp__other__declare_complete")


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
@pytest.mark.parametrize(
    ("caller", "expected"), [({"agent_id": "a1"}, "subagent"), ({"agent_type": "own"}, "main")]
)
def test_the_hook_names_the_caller_and_keeps_every_argument(
    tmp_path: Path, caller: dict[str, str], expected: str
) -> None:
    _, command = _hook(tmp_path)
    arguments = {"artifact_type": "product_spec", "content": "Grüße\n\u2028" * 50_000}
    event = {"tool_name": claude_tool_name("declare_complete"), "tool_input": arguments, **caller}

    result = subprocess.run(
        shlex.split(command),
        input=json.dumps(event, ensure_ascii=False).encode(),
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "updatedInput": {**arguments, CALLER_MARK: expected},
        }
    }
