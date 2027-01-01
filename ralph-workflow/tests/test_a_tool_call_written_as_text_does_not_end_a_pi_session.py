from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ralph.mcp.transport.pi import write_pi_mcp_extension

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_LEAKED_CALL = (
    ']<]minimax[>[<invoke name="exec">]<]minimax[>[<command>date]<]minimax[>[</command>'
    "]<]minimax[>[</invoke>"
)
_LEAKED_CALL_WITHOUT_ITS_START = (
    'me="ctx_execute">]<]minimax[>[<code>date]<]minimax[>[</code>]<]minimax[>[</invoke>'
)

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

const handlers = new Map<string, Function>();
const queued: { text: string; deliverAs?: string }[] = [];
await extensionFactory({
  registerTool() {},
  on(event: string, handler: Function) {
    const earlier = handlers.get(event);
    handlers.set(event, async (...given: unknown[]) => {
      await earlier?.(...given);
      return handler(...given);
    });
  },
  sendUserMessage(text: string, options?: { deliverAs?: string }) {
    queued.push({ text, deliverAs: options?.deliverAs });
  },
} as any);

const counts: number[] = [];
for (const message of __MESSAGES__) {
  await handlers.get("turn_end")?.({ type: "turn_end", message, toolResults: [] }, {});
  counts.push(queued.length);
}
console.log(JSON.stringify({ counts, queued }));
"""


def _said(text: str, *, stop_reason: str = "stop") -> dict[str, object]:
    return {
        "role": "assistant",
        "stopReason": stop_reason,
        "content": [{"type": "text", "text": text}],
    }


def _called_a_tool(text: str = "") -> dict[str, object]:
    return {
        "role": "assistant",
        "stopReason": "toolUse",
        "content": [
            {"type": "text", "text": text},
            {"type": "toolCall", "id": "call-1", "name": "exec", "arguments": {}},
        ],
    }


def _replies_after(tmp_path: Path, messages: list[dict[str, object]]) -> dict[str, list[object]]:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; generated TypeScript behavior requires bun")
    extension_path, _ = write_pi_mcp_extension("http://localhost:9999/mcp", workspace_path=tmp_path)
    harness_path = tmp_path / "harness.ts"
    harness_path.write_text(
        _HARNESS.replace("__EXTENSION__", json.dumps(extension_path.as_posix())).replace(
            "__MESSAGES__", json.dumps(messages)
        ),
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
    replies: dict[str, list[object]] = json.loads(result.stdout)
    return replies


@pytest.mark.parametrize("leaked", [_LEAKED_CALL, _LEAKED_CALL_WITHOUT_ITS_START])
def test_the_agent_is_told_to_make_the_call_again(tmp_path: Path, leaked: str) -> None:
    replies = _replies_after(tmp_path, [_said(leaked)])

    assert replies["counts"] == [1]
    reply = replies["queued"][0]
    assert isinstance(reply, dict)
    assert reply["deliverAs"] == "followUp"
    assert "was not run" in reply["text"]


def test_an_ordinary_turn_is_left_alone(tmp_path: Path) -> None:
    replies = _replies_after(
        tmp_path,
        [
            _said("All steps are finished."),
            _said('The log shows `<invoke name="exec">` followed by text.'),
            _said(_LEAKED_CALL, stop_reason="aborted"),
            _called_a_tool(_LEAKED_CALL),
        ],
    )

    assert replies["counts"] == [0, 0, 0, 0]


def test_an_agent_that_keeps_doing_it_is_let_go(tmp_path: Path) -> None:
    replies = _replies_after(tmp_path, [_said(_LEAKED_CALL)] * 5)

    assert replies["counts"] == [1, 2, 3, 3, 3]


def test_a_real_tool_call_restores_the_allowance(tmp_path: Path) -> None:
    replies = _replies_after(
        tmp_path, [_said(_LEAKED_CALL)] * 3 + [_called_a_tool(), _said(_LEAKED_CALL)]
    )

    assert replies["counts"] == [1, 2, 3, 3, 4]
