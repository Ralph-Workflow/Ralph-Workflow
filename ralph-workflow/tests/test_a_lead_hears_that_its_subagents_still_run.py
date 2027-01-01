from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from ralph.agents.completion_signals import (
    completion_signals_terminal,
    counting_refused_declaration,
    evaluate_completion,
)
from ralph.mcp.protocol.env import DEV_DEADLINE_EPOCH_ENV, DEV_WARN_EPOCH_ENV
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.runtime import (
    JsonRpcRequest,
    McpServer,
    ServerState,
    build_ralph_tool_registry,
)
from ralph.mcp.tools.names import CALLER_MARK, RUNNING_SUBAGENTS_MARK
from ralph.mcp.transport import opencode
from ralph.workspace.fs import FsWorkspace
from tests._support.typed_accessors import must_mapping


class _Lead:
    def __init__(self, root: Path, session_id: str = "development-1") -> None:
        session = AgentSession(
            session_id=session_id,
            run_id="run-1",
            drain="development",
            capabilities={"artifact.submit"},
        )
        workspace = FsWorkspace(root)
        self._server = McpServer(session, workspace, build_ralph_tool_registry(session, workspace))

    def declare(self, running: object = None, caller: str = "main") -> str | None:
        arguments = {"summary": "done", CALLER_MARK: caller, RUNNING_SUBAGENTS_MARK: running}
        response, _ = self._server.handle_request(
            JsonRpcRequest(
                jsonrpc="2.0",
                method="tools/call",
                params={"name": "declare_complete", "arguments": arguments},
                msg_id=1,
            ),
            ServerState.RUNNING,
        )
        assert response is not None
        result = must_mapping(response.result)
        return json.dumps(result.get("content")) if result.get("isError") is True else None


@pytest.fixture(autouse=True)
def no_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DEV_WARN_EPOCH_ENV, raising=False)
    monkeypatch.delenv(DEV_DEADLINE_EPOCH_ENV, raising=False)


def _is_over(root: Path) -> bool:
    return completion_signals_terminal(evaluate_completion(root, run_id="run-1"))


def test_a_lead_is_told_once_and_may_then_declare(tmp_path: Path) -> None:
    lead = _Lead(tmp_path)

    note = lead.declare(["V-1 visual", "W-2 audio"])

    assert note is not None
    assert "2 subagents are still running" in note
    assert "V-1 visual" in note
    assert "W-2 audio" in note
    assert "Ending your turn cancels them at once" in note
    assert "between your tool calls" in note
    assert "sleep 40" in note
    assert "To end anyway, call" in note
    assert "minutes" not in note
    assert not _is_over(tmp_path)
    assert lead.declare(["V-1 visual"]) is None
    assert _is_over(tmp_path)
    assert _Lead(tmp_path, "development-2").declare(["V-1 visual"]) is not None


def test_a_lead_that_ends_after_the_note_has_completed(tmp_path: Path) -> None:
    assert _Lead(tmp_path).declare(["V-1 visual"]) is not None

    ended = counting_refused_declaration(evaluate_completion)(tmp_path, run_id="run-1")

    assert completion_signals_terminal(ended)


@pytest.mark.parametrize("running", [None, [], "V-1 visual", [None, 3], {"title": "V-1"}])
def test_without_a_known_running_subagent_nothing_is_said(tmp_path: Path, running: object) -> None:
    assert _Lead(tmp_path).declare(running) is None
    assert _is_over(tmp_path)


def test_only_the_main_agent_gets_the_note(tmp_path: Path) -> None:
    assert _Lead(tmp_path).declare(["V-1 visual"], caller="unknown") is None


def test_the_note_says_how_long_is_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = time.time()
    monkeypatch.setenv(DEV_WARN_EPOCH_ENV, str(now + 600))
    monkeypatch.setenv(DEV_DEADLINE_EPOCH_ENV, str(now + 70 * 60 + 30))

    assert "70 minutes" in (_Lead(tmp_path).declare(["V-1 visual"]) or "")


def test_a_lead_that_is_running_out_of_time_is_not_held_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    monkeypatch.setenv(DEV_WARN_EPOCH_ENV, str(now - 1))
    monkeypatch.setenv(DEV_DEADLINE_EPOCH_ENV, str(now + 300))

    assert _Lead(tmp_path).declare(["V-1 visual"]) is None


def test_titles_stay_short_and_few(tmp_path: Path) -> None:
    note = _Lead(tmp_path).declare([f"part {n}\n{'x' * 500}" for n in range(9)])

    assert note is not None
    assert "9 subagents" in note
    assert "part 4" in note
    assert "part 5" not in note
    assert len(note) < 1500


_HARNESS = """
import { RalphCaller } from __PLUGIN__;

const kids = [{ id: "a", title: "V-1 visual" }, { id: "b", title: "W-2 audio" }, { id: "c", title: "X-3" }];
const busy = { a: { type: "busy" }, b: { type: "retry" }, c: { type: "idle" }, stranger: { type: "busy" } };
const never = () => new Promise(() => {});
const broken = async () => { throw new Error("no answer"); };
const cases = {
  busy: [async () => ({ data: kids }), async () => ({ data: busy })],
  idle: [async () => ({ data: kids }), async () => ({ data: {} })],
  childless: [async () => ({ data: [] }), async () => ({ data: busy })],
  broken: [async () => ({ data: kids }), broken],
  refused: [async () => ({ error: "no" }), async () => ({ data: busy })],
  slow: [never, async () => ({ data: busy })],
  old: [async () => ({ data: kids }), undefined],
};
const limit = globalThis.setTimeout;
globalThis.setTimeout = (run, ms) => limit(run, ms / 100);
const seen = {};
for (const [name, [children, status]] of Object.entries(cases)) {
  const get = async ({ path }) => ({ data: { id: path.id, parentID: path.id === "kid" ? "lead" : undefined } });
  const hooks = await RalphCaller({ client: { session: { get, children, status } } });
  const ask = async (tool, sessionID) => {
    const args = { __MARK__: ["made up"] };
    await hooks["tool.execute.before"]({ tool, sessionID, callID: "1" }, { args });
    return args.__MARK__ ?? null;
  };
  seen[name] = await ask("ralph_declare_complete", "lead");
  if (name === "busy") {
    seen.subagent = await ask("ralph_declare_complete", "kid");
    seen.submit = await ask("ralph_ralph_submit_md_artifact", "lead");
  }
}
console.log(JSON.stringify(seen));
"""


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_the_plugin_names_only_subagents_that_opencode_reports_as_working(tmp_path: Path) -> None:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; the plugin's behavior requires bun")
    plugin = Path(opencode.__file__).with_name("opencode_caller_plugin.mjs")
    harness = tmp_path / "harness.mjs"
    harness.write_text(
        _HARNESS.replace("__PLUGIN__", json.dumps(str(plugin))).replace(
            "__MARK__", RUNNING_SUBAGENTS_MARK
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [bun, "run", str(harness)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    seen = must_mapping(json.loads(result.stdout))
    assert seen.pop("busy") == ["V-1 visual", "W-2 audio"]
    assert set(seen.values()) == {None}, seen
