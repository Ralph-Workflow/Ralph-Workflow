from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ralph.mcp.transport.pi import write_pi_mcp_extension

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_LEAKED_CALL = '<invoke name="exec"><command>date</command></invoke>'
_LEAD_SESSION = "lead-session"

_REGISTRY = """
export const registered = [];
export function registerRequiredChildExtensions(input) {
  registered.push(input);
  return { dispose() { registered.push("disposed"); } };
}
"""

_LEAD_HARNESS = """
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

const handlers = new Map<string, Function>();
await extensionFactory({
  registerTool() {},
  on(event: string, handler: Function) {
    const earlier = handlers.get(event);
    handlers.set(event, async (...given: unknown[]) => {
      await earlier?.(...given);
      return handler(...given);
    });
  },
  sendUserMessage() {},
} as any);
const context = { sessionManager: { getSessionId: () => "lead-session" } };
await handlers.get("session_start")?.({ type: "session_start" }, context);
await handlers.get("session_shutdown")?.({ type: "session_shutdown" }, context);
const registry = __REGISTRY__;
console.log(JSON.stringify(registry ? (await import(registry)).registered : []));
"""

_WORKER_HARNESS = """
import extensionFactory from __EXTENSION__;

const handlers = new Map<string, Function>();
const queued: string[] = [];
let tools = 0;
await extensionFactory({
  registerTool() { tools += 1; },
  on(event: string, handler: Function) {
    const earlier = handlers.get(event);
    handlers.set(event, async (...given: unknown[]) => {
      await earlier?.(...given);
      return handler(...given);
    });
  },
  sendUserMessage(text: string) { queued.push(text); },
} as any);
const message = {
  role: "assistant",
  stopReason: "stop",
  content: [{ type: "text", text: __LEAKED__ }],
};
await handlers.get("turn_end")?.({ type: "turn_end", message, toolResults: [] }, {});
console.log(JSON.stringify({ queued, tools }));
"""


def _run(tmp_path: Path, source: str, agent_dir: Path) -> object:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; generated TypeScript behavior requires bun")
    harness_path = tmp_path / "harness.ts"
    harness_path.write_text(source, encoding="utf-8")
    result = subprocess.run(
        [bun, "run", str(harness_path)],
        cwd=tmp_path,
        env={**os.environ, "PI_CODING_AGENT_DIR": str(agent_dir)},
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    answer: object = json.loads(result.stdout)
    return answer


def _install_subagents_package(agent_dir: Path) -> Path:
    package = agent_dir / "npm" / "node_modules" / "pi-subagents"
    package.mkdir(parents=True)
    exports = {"./required-child-extensions": {"default": "./registry.js"}}
    (package / "package.json").write_text(
        json.dumps({"name": "pi-subagents", "type": "module", "exports": exports}),
        encoding="utf-8",
    )
    registry = package / "registry.js"
    registry.write_text(_REGISTRY, encoding="utf-8")
    return registry


def _lead_registrations(tmp_path: Path, agent_dir: Path, registry: Path | None) -> object:
    extension_path, _ = write_pi_mcp_extension("http://localhost:9999/mcp", workspace_path=tmp_path)
    source = _LEAD_HARNESS.replace("__EXTENSION__", json.dumps(extension_path.as_posix())).replace(
        "__REGISTRY__", json.dumps(registry.as_posix() if registry else "")
    )
    return _run(tmp_path, source, agent_dir)


def test_every_worker_of_the_session_loads_the_recovery(tmp_path: Path) -> None:
    agent_dir = tmp_path / "agent"
    registrations = _lead_registrations(tmp_path, agent_dir, _install_subagents_package(agent_dir))

    assert isinstance(registrations, list)
    registration, disposed = registrations
    assert registration["sessionId"] == _LEAD_SESSION
    assert disposed == "disposed"
    [extension] = registration["extensions"]
    source = _WORKER_HARNESS.replace("__EXTENSION__", json.dumps(extension["path"])).replace(
        "__LEAKED__", json.dumps(_LEAKED_CALL)
    )
    worker = _run(tmp_path, source, agent_dir)
    assert isinstance(worker, dict)
    assert len(worker["queued"]) == 1
    assert "was not run" in worker["queued"][0]
    assert worker["tools"] == 0


def test_the_lead_starts_normally_without_the_subagents_package(tmp_path: Path) -> None:
    assert _lead_registrations(tmp_path, tmp_path / "agent", None) == []
