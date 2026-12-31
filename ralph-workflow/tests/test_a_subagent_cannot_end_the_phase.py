from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.agents.completion_signals import completion_signals_terminal, evaluate_completion
from ralph.agents.execution_state import OpenCodeExecutionStrategy
from ralph.agents.invoke import (
    AgentInvocationError,
    CompletionCheckOptions,
    check_process_result,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.runtime import (
    JsonRpcRequest,
    McpServer,
    ServerState,
    build_ralph_tool_registry,
)
from ralph.mcp.tools.names import CALLER_MARK, PHASE_ENDING_TOOLS, claude_tool_name
from ralph.mcp.transport.opencode import build_opencode_provider_config
from ralph.phases.required_artifacts import RequiredArtifact
from ralph.workspace.fs import FsWorkspace
from tests._support.typed_accessors import must_mapping
from tests.fake_handle import _FakeHandle

if TYPE_CHECKING:
    from collections.abc import Iterator

_RUN_ID = "run-1"
_SUBMIT = "ralph_submit_md_artifact"
_DECLARE = "declare_complete"
_OPENCODE_PREFIX = "ralph_"
_ARTIFACT = RequiredArtifact(
    phase="planning",
    artifact_type="product_spec",
    artifact_path=".agent/artifacts/product_spec.md",
    markdown_path=None,
    normalizer=None,
)


def _spec(goal: str) -> str:
    return f"""---
type: product_spec
---
## Title
- [T1] Title
## Scope
- [S1] Scope
## Goals
- [G1] {goal}
## Users
- [U1] Agents
## Success Criteria
- [C1] The whole work is done
"""


class _Phase:
    def __init__(self, root: Path) -> None:
        self.root = root
        session = AgentSession(
            session_id="planning-1",
            run_id=_RUN_ID,
            drain="planning",
            capabilities={
                "artifact.submit",
                "artifact.plan_read",
                "artifact.plan_write",
                "workspace.read",
            },
            required_artifact_type="product_spec",
        )
        workspace = FsWorkspace(root)
        self._server = McpServer(session, workspace, build_ralph_tool_registry(session, workspace))

    def call(
        self,
        tool: str,
        arguments: dict[str, object],
        caller: str | None,
        metadata: dict[str, object] | None = None,
    ) -> tuple[bool, str]:
        marked = arguments if caller is None else {**arguments, CALLER_MARK: caller}
        params: dict[str, object] = {"name": tool, "arguments": marked}
        if metadata is not None:
            params["_meta"] = metadata
        response, _ = self._server.handle_request(
            JsonRpcRequest(jsonrpc="2.0", method="tools/call", params=params, msg_id=1),
            ServerState.RUNNING,
        )
        assert response is not None
        result = must_mapping(response.result)
        return result.get("isError") is True, json.dumps(result.get("content"))

    def submit(self, goal: str, caller: str | None) -> tuple[bool, str]:
        return self.call(_SUBMIT, {"artifact_type": "product_spec", "content": _spec(goal)}, caller)

    def declare(
        self, caller: str | None, metadata: dict[str, object] | None = None
    ) -> tuple[bool, str]:
        return self.call(_DECLARE, {"summary": "done"}, caller, metadata)

    def is_over(self) -> bool:
        return completion_signals_terminal(
            evaluate_completion(
                self.root,
                required_artifact=_ARTIFACT,
                run_id=_RUN_ID,
            )
        )

    def result(self) -> str | None:
        path = self.root / ".agent" / "artifacts" / "product_spec.md"
        return path.read_text(encoding="utf-8") if path.exists() else None


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    told: list[str] = []
    sink = logger.add(told.append, level="WARNING", format="{message}")
    yield told
    logger.remove(sink)


def _about_the_caller(warnings: list[str]) -> list[str]:
    return [line for line in warnings if "caller could not be determined" in line]


def test_a_subagent_that_declares_submits_and_declares_again_changes_nothing(
    tmp_path: Path,
) -> None:
    phase = _Phase(tmp_path)

    answers = [
        phase.declare("subagent"),
        phase.submit("A part", "subagent"),
        phase.declare("subagent"),
    ]

    assert not phase.is_over()
    assert phase.result() is None
    for refused, text in answers:
        assert refused
        assert "Only the main agent submits" in text
        assert "Do not call this tool again" in text
        assert "final message" in text
        assert "artifact_type" not in text


def test_the_main_agents_result_stands_after_a_subagent_tried(tmp_path: Path) -> None:
    phase = _Phase(tmp_path)
    assert not phase.submit("Everything", "main")[0]
    phase.submit("A part", "subagent")
    phase.declare("subagent")

    assert not phase.is_over()
    assert not phase.declare("main")[0]
    assert phase.is_over()
    assert "Everything" in (phase.result() or "")


@pytest.mark.parametrize("tool", PHASE_ENDING_TOOLS)
def test_every_call_that_can_end_a_phase_is_refused_for_a_subagent(
    tmp_path: Path, tool: str
) -> None:
    refused, text = _Phase(tmp_path).call(tool, {"artifact_type": "product_spec"}, "subagent")

    assert refused
    assert "Only the main agent submits" in text


def test_the_full_name_of_a_tool_is_no_way_round_the_refusal(tmp_path: Path) -> None:
    phase = _Phase(tmp_path)

    refused, text = phase.call(claude_tool_name(_DECLARE), {"summary": "done"}, "subagent")

    assert refused
    assert "Only the main agent submits" in text
    assert not phase.is_over()


def test_a_call_that_cannot_end_the_phase_says_nothing_about_its_caller(
    tmp_path: Path, warnings: list[str]
) -> None:
    (tmp_path / "notes.txt").write_text("found", encoding="utf-8")

    refused, text = _Phase(tmp_path).call("read_file", {"path": "notes.txt"}, None)

    assert not refused
    assert "found" in text
    assert _about_the_caller(warnings) == []


@pytest.mark.parametrize("caller", [None, "unknown"])
def test_an_unknown_caller_is_accepted_and_told_once_by_field_names(
    tmp_path: Path, warnings: list[str], caller: str | None
) -> None:
    phase = _Phase(tmp_path)

    refused, text = phase.declare(caller, {"vendor/threadId": "private-value"})
    assert refused
    assert text.index("another agent started you") < text.index("Next: call")
    assert not phase.submit("Everything", caller)[0]
    assert not phase.declare(caller)[0]

    assert phase.is_over()
    told = _about_the_caller(warnings)
    assert len(told) == 1
    assert "vendor/threadId" in told[0]
    assert "private-value" not in "".join(warnings)


@pytest.mark.parametrize(
    ("prefix", "caller", "names_the_plugin"),
    [(_OPENCODE_PREFIX, None, True), (_OPENCODE_PREFIX, "unknown", False), ("", None, False)],
)
def test_a_caller_plugin_that_opencode_did_not_load_is_named(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    warnings: list[str],
    prefix: str,
    caller: str | None,
    names_the_plugin: bool,
) -> None:
    monkeypatch.setenv("RALPH_MCP_TOOL_NAME_PREFIX", prefix)

    _Phase(tmp_path).declare(caller)

    told = _about_the_caller(warnings)
    assert len(told) == 1
    assert ("did not load" in told[0]) is names_the_plugin
    assert "a subagent could end this phase" in told[0]


def test_the_main_agent_is_known_without_a_warning(tmp_path: Path, warnings: list[str]) -> None:
    phase = _Phase(tmp_path)

    assert not phase.submit("Everything", "main")[0]
    assert not phase.declare("main")[0]
    assert _about_the_caller(warnings) == []


@pytest.mark.parametrize(
    "location", [".agent/artifacts/product_spec.md", ".agent/tmp/product_spec.md"]
)
def test_a_subagents_refused_declaration_does_not_count_after_the_process_ended(
    tmp_path: Path, location: str
) -> None:
    phase = _Phase(tmp_path)
    phase.declare("subagent")
    written = tmp_path / location
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text(_spec("A part"), encoding="utf-8")

    with pytest.raises(AgentInvocationError):
        check_process_result(
            _FakeHandle(returncode=0),
            "opencode",
            ["work"],
            CompletionCheckOptions(
                execution_strategy=OpenCodeExecutionStrategy(),
                workspace_path=tmp_path,
                required_artifact=_ARTIFACT,
                completion_run_id=_RUN_ID,
            ),
            _clock=FakeClock(),
        )


@pytest.mark.parametrize(
    "location", [".agent/artifacts/product_spec.md", ".agent/tmp/product_spec.md"]
)
def test_a_file_written_without_a_submission_does_not_end_the_phase(
    tmp_path: Path, location: str
) -> None:
    phase = _Phase(tmp_path)
    phase.declare("main")
    written = tmp_path / location
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text(_spec("A part"), encoding="utf-8")
    phase.declare("subagent")

    assert not phase.is_over()


@pytest.fixture
def opencode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _OpenCode:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("OPENCODE_TEST_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENCODE_TEST_MANAGED_CONFIG_DIR", str(tmp_path / "managed"))
    monkeypatch.delenv("OPENCODE_CONFIG", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("OPENCODE_DISABLE_PROJECT_CONFIG", raising=False)
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    return _OpenCode(tmp_path)


class _OpenCode:
    def __init__(self, root: Path) -> None:
        self.settings = root / "xdg" / "opencode"
        self.project = root / "repo"

    def install_packages(self, directory: Path, *, finished: bool = True) -> None:
        packages = directory / "node_modules"
        (packages / "@opencode-ai" / "plugin").mkdir(parents=True)
        if finished:
            (packages / ".package-lock.json").write_text("{}", encoding="utf-8")

    def plugins(self, existing: str | None = None) -> list[object]:
        text, _ = build_opencode_provider_config(
            existing, "http://127.0.0.1:9999/mcp", workspace_path=self.project
        )
        plugins = must_mapping(json.loads(text)).get("plugin", [])
        assert isinstance(plugins, list)
        return plugins


def test_opencode_is_given_the_caller_plugin_after_the_users_own(opencode: _OpenCode) -> None:
    others, own = opencode.plugins(json.dumps({"plugin": ["their-plugin"]}))

    assert others == "their-plugin"
    assert isinstance(own, str), "older OpenCode versions accept only strings here"
    assert Path(own.removeprefix("file://")).is_file()


def test_the_plugin_never_makes_opencode_wait_for_its_packages(opencode: _OpenCode) -> None:
    assert opencode.plugins() == []

    opencode.install_packages(opencode.settings)
    assert len(opencode.plugins()) == 1

    project_settings = opencode.project / ".opencode"
    project_settings.mkdir()
    assert opencode.plugins() == []

    opencode.install_packages(project_settings)
    assert len(opencode.plugins()) == 1


def test_an_unfinished_package_installation_is_not_waited_for(opencode: _OpenCode) -> None:
    opencode.install_packages(opencode.settings, finished=False)

    assert opencode.plugins() == []


@pytest.mark.parametrize(("own", "expected"), [(["their-plugin"], 1), ([], 0)])
def test_opencode_waits_anyway_when_the_user_configured_a_plugin(
    opencode: _OpenCode, own: list[str], expected: int
) -> None:
    opencode.settings.mkdir(parents=True)
    (opencode.settings / "opencode.json").write_text(json.dumps({"plugin": own}), encoding="utf-8")

    assert len(opencode.plugins()) == expected


_HARNESS = """
import { RalphCaller } from __PLUGIN__;

const sessions = { parent: { id: "parent" }, child: { id: "child", parentID: "parent" }, swapped: { id: "x" } };
let lookups = 0;
const client = { session: { get: async ({ path }) => {
  lookups += 1;
  if (path.id === "broken") throw new Error("no answer");
  return { data: sessions[path.id] };
} } };
const hooks = await RalphCaller({ client });
const marks = [];
await hooks["tool.execute.before"](
  { tool: "ralph_declare_complete", sessionID: "parent", callID: "0" },
  { args: Object.freeze({}) },
);
for (const [tool, sessionID] of __CALLS__) {
  const args = { artifact_type: "product_spec" };
  await hooks["tool.execute.before"]({ tool, sessionID, callID: "1" }, { args });
  marks.push(args[__MARK__] ?? null);
}
console.log(JSON.stringify([marks, lookups]));
"""


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_the_plugin_marks_who_calls_a_tool_that_ends_a_phase(
    tmp_path: Path, opencode: _OpenCode
) -> None:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; the plugin's behavior requires bun")
    opencode.install_packages(opencode.settings)
    calls = [
        *((f"ralph_{tool}", "child") for tool in PHASE_ENDING_TOOLS),
        ("ralph_mcp__ralph__declare_complete", "child"),
        ("ralph_declare_complete", "parent"),
        ("ralph_declare_complete", "missing"),
        ("ralph_declare_complete", "broken"),
        ("ralph_declare_complete", "broken"),
        ("ralph_declare_complete", "swapped"),
        ("ralph_read_file", "child"),
        ("other_declare_complete", "child"),
    ]
    harness = tmp_path / "harness.mjs"
    harness.write_text(
        _HARNESS.replace("__PLUGIN__", json.dumps(opencode.plugins()[0]))
        .replace("__CALLS__", json.dumps(calls))
        .replace("__MARK__", json.dumps(CALLER_MARK)),
        encoding="utf-8",
    )

    result = subprocess.run(
        [bun, "run", str(harness)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [
        [*["subagent"] * 5, "main", *["unknown"] * 4, None, None],
        6,
    ]
