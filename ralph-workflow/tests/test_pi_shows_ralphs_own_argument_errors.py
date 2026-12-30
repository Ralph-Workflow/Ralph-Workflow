from __future__ import annotations

import json
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.transport.pi import write_pi_mcp_extension

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_HARNESS = """
import extensionFactory from __EXTENSION__;

const inputSchema = {
  type: "object",
  properties: { path: { type: "string" }, line_start: { type: "integer" } },
  required: ["path"],
  allOf: [{ not: { required: ["line_start", "limit"] } }],
};
globalThis.fetch = (async (_url: string, init?: RequestInit): Promise<Response> => {
  const body = JSON.parse(String(init?.body ?? "{}"));
  if (body.method === "notifications/initialized") return new Response(null, { status: 202 });
  const tools = [{ name: "read_file", inputSchema }];
  const result = body.method === "tools/list" ? { tools } : {};
  return new Response(JSON.stringify({ jsonrpc: "2.0", id: body.id, result }), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}) as typeof fetch;

const registered: any[] = [];
await extensionFactory({
  registerTool(tool: any) { registered.push(tool); },
  on() {},
  sendUserMessage() {},
} as any);
console.log(JSON.stringify(registered[0].parameters));
"""


def test_argument_combinations_are_judged_by_ralph_not_by_pi(tmp_path: Path) -> None:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; generated TypeScript behavior requires bun")
    extension, _ = write_pi_mcp_extension("http://localhost:9999/mcp", workspace_path=tmp_path)
    harness = tmp_path / "harness.ts"
    harness.write_text(
        _HARNESS.replace("__EXTENSION__", json.dumps(extension.as_posix())), encoding="utf-8"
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
    assert json.loads(result.stdout) == {
        "type": "object",
        "properties": {"path": {"type": "string"}, "line_start": {"type": "integer"}},
        "required": ["path"],
    }
