from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ralph.mcp.transport.pi import SESSION_LIMIT_MS_ENV, write_pi_mcp_extension

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_LOADED_AT_MS = 1_000_000
_CALLED_AT_MS = 1_240_000
_SESSION_LIMIT_MS = 5_340_000
_TIME_LEFT_MS = _SESSION_LIMIT_MS - (_CALLED_AT_MS - _LOADED_AT_MS)

_HARNESS = """
let now = __LOADED_AT__;
Date.now = () => now;
globalThis.fetch = (async (_url: string, init?: RequestInit): Promise<Response> => {
  const body = JSON.parse(String(init?.body ?? "{}"));
  if (body.method === "notifications/initialized") return new Response(null, { status: 202 });
  const result = body.method === "tools/list" ? { tools: [] } : {};
  return new Response(JSON.stringify({ jsonrpc: "2.0", id: body.id, result }), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}) as typeof fetch;

const { default: extensionFactory } = await import(__EXTENSION__);
const handlers: [string, Function][] = [];
await extensionFactory({
  registerTool() {},
  on(event: string, handler: Function) { handlers.push([event, handler]); },
  sendUserMessage() {},
} as any);
now = __CALLED_AT__;
const event = { type: "tool_call", toolCallId: "call-1", ...__CALL__ };
for (const [name, handler] of handlers) if (name === "tool_call") await handler(event, {});
console.log(JSON.stringify(event.input));
"""


def _launch_pi_runs(
    tmp_path: Path,
    given: dict[str, object],
    *,
    tool: str = "subagent",
    session_limit_ms: int | None = _SESSION_LIMIT_MS,
) -> dict[str, object]:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; generated TypeScript behavior requires bun")
    extension, _ = write_pi_mcp_extension("http://localhost:9999/mcp", workspace_path=tmp_path)
    harness_path = tmp_path / "harness.ts"
    harness_path.write_text(
        _HARNESS.replace("__EXTENSION__", json.dumps(extension.as_posix()))
        .replace("__CALL__", json.dumps({"toolName": tool, "input": given}))
        .replace("__LOADED_AT__", str(_LOADED_AT_MS))
        .replace("__CALLED_AT__", str(_CALLED_AT_MS)),
        encoding="utf-8",
    )
    env = {} if session_limit_ms is None else {SESSION_LIMIT_MS_ENV: str(session_limit_ms)}
    result = subprocess.run(
        [bun, "run", str(harness_path)],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    ran: dict[str, object] = json.loads(result.stdout)
    return ran


def test_a_worker_launched_without_a_limit_gets_the_time_the_session_has_left(
    tmp_path: Path,
) -> None:
    ran = _launch_pi_runs(tmp_path, {"agent": "scout", "task": "read"})

    assert ran == {"agent": "scout", "task": "read", "timeoutMs": _TIME_LEFT_MS}


def test_a_launch_that_names_no_agent_starts_a_worker(tmp_path: Path) -> None:
    ran = _launch_pi_runs(tmp_path, {"task": "build", "timeoutMs": 900_000})

    assert ran == {"agent": "worker", "task": "build", "timeoutMs": 900_000}


@pytest.mark.parametrize(
    ("given_options", "ran_options"),
    [
        (None, {"timeoutMs": _TIME_LEFT_MS}),
        ({"output": "report.md"}, {"output": "report.md", "timeoutMs": _TIME_LEFT_MS}),
        ({"timeoutMs": 900_000}, {"timeoutMs": 900_000}),
    ],
)
def test_a_resumed_worker_gets_the_time_the_session_has_left(
    tmp_path: Path, given_options: dict[str, object] | None, ran_options: dict[str, object]
) -> None:
    given: dict[str, object] = {"id": "run-1", "message": "go on"}
    if given_options is not None:
        given["options"] = given_options

    ran = _launch_pi_runs(tmp_path, given, tool="subagent_resume")

    assert ran == {"id": "run-1", "message": "go on", "options": ran_options}


def test_without_a_session_limit_pi_keeps_its_own_default(tmp_path: Path) -> None:
    ran = _launch_pi_runs(tmp_path, {"agent": "worker", "task": "build"}, session_limit_ms=None)

    assert ran == {"agent": "worker", "task": "build"}


@pytest.mark.parametrize(
    ("tool", "given"),
    [
        ("subagent", {"tasks": [{"agent": "worker", "task": "build"}]}),
        ("subagent", {}),
        ("subagent_resume", {"id": "stopped-workflow"}),
        ("subagent_wait", {"id": "run-1"}),
        ("delegate", {"task": "build"}),
    ],
)
def test_every_other_call_is_left_alone(
    tmp_path: Path, tool: str, given: dict[str, object]
) -> None:
    assert _launch_pi_runs(tmp_path, given, tool=tool) == given
