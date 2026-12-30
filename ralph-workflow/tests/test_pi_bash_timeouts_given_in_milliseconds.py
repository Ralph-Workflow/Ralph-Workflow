from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ralph.mcp.transport.pi import write_pi_mcp_extension

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_HARNESS = """
import extensionFactory from __EXTENSION__;

globalThis.fetch = (async (_url: string, init?: RequestInit): Promise<Response> => {
  const body = JSON.parse(String(init?.body ?? "{}"));
  if (body.method === "notifications/initialized") return new Response(null, { status: 202 });
  const result = body.method === "tools/list" ? { tools: [] } : {};
  return new Response(JSON.stringify({ jsonrpc: "2.0", id: body.id, result }), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}) as typeof fetch;

const handlers: [string, Function][] = [];
await extensionFactory({
  registerTool() {},
  on(event: string, handler: Function) { handlers.push([event, handler]); },
  sendUserMessage() {},
} as any);
const event = { type: "tool_call", toolCallId: "call-1", ...__CALL__ };
for (const [name, handler] of handlers) if (name === "tool_call") await handler(event, {});
console.log(JSON.stringify(event.input));
"""


def _input_pi_runs(
    tmp_path: Path, extension: str, tool: str, given: dict[str, object]
) -> dict[str, object]:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; generated TypeScript behavior requires bun")
    lead_extension, _ = write_pi_mcp_extension("http://localhost:9999/mcp", workspace_path=tmp_path)
    harness_path = tmp_path / "harness.ts"
    harness_path.write_text(
        _HARNESS.replace(
            "__EXTENSION__", json.dumps(lead_extension.with_name(extension).as_posix())
        ).replace("__CALL__", json.dumps({"toolName": tool, "input": given})),
        encoding="utf-8",
    )
    result = subprocess.run(
        [bun, "run", str(harness_path)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    ran: dict[str, object] = json.loads(result.stdout)
    return ran


@pytest.mark.parametrize("extension", ["ralph_pi_mcp_extension.ts", "ralph_pi_worker_extension.ts"])
def test_a_limit_given_in_milliseconds_is_applied_in_seconds(
    tmp_path: Path, extension: str
) -> None:
    ran = _input_pi_runs(tmp_path, extension, "bash", {"command": "make", "timeout": 600_000})

    assert ran == {"command": "make", "timeout": 600}


@pytest.mark.parametrize(
    ("tool", "given"),
    [
        ("bash", {"command": "make", "timeout": 7200}),
        ("bash", {"command": "make"}),
        ("subagent_wait", {"timeout": 600_000}),
    ],
)
def test_every_other_call_is_left_alone(
    tmp_path: Path, tool: str, given: dict[str, object]
) -> None:
    assert _input_pi_runs(tmp_path, "ralph_pi_mcp_extension.ts", tool, given) == given
