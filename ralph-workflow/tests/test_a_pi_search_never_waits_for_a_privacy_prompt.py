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
Object.defineProperty(process, "platform", { value: __PLATFORM__ });
globalThis.fetch = (async (_url: string, init: { body: string }) => {
  const { id } = JSON.parse(init.body);
  return new Response(JSON.stringify({ jsonrpc: "2.0", id, result: { tools: [] } }), {
    headers: { "content-type": "application/json" },
  });
}) as any;
const { default: extensionFactory } = await import(__EXTENSION__);

const handlers: Function[] = [];
await extensionFactory({
  on(event: string, handler: Function) { if (event === "tool_call") handlers.push(handler); },
  sendUserMessage() {},
  registerTool() {},
} as any);
const answers = [];
for (const [toolName, input] of __CALLS__) {
  let refused = null;
  for (const handler of handlers) {
    const answer = await handler({ type: "tool_call", toolCallId: "call-1", toolName, input }, {});
    if (answer?.block) refused = answer.reason;
  }
  answers.push(refused);
}
console.log(JSON.stringify(answers));
"""

_WAITING = [
    "find ~ -name settings.cfg -maxdepth 4",
    'cd "/repo" && ls | head; find ~ -name "settings.cfg" 2>/dev/null | head -5; echo done',
    'find "$HOME" -name x',
    "find ${HOME}/ -type d",
    "find / -name godot 2>/dev/null",
    "find /Users/someone -name x",
    "find ~/Library -name x",
    'find "$HOME/Library/Group Containers" -name x',
    'grep -rl "needle" /',
    'rg "two words" ~',
    "du -sh ~/*",
    "sudo find / -name x",
    "for n in a b; do find ~ -name $n; done",
    "X=$(find / -name x)",
]

_QUICK = [
    "find . -name settings.cfg",
    "find ~ -maxdepth 2 -name settings.cfg",
    "find ~/.config ~/Projects -name settings.cfg",
    "find /Volumes/disk/repo -name x",
    "find ~/Library/Fonts -name x",
    'grep -n "a / b" file.gd',
    "grep -c x / ",
    "grep -rn -F -e '//' -e '/*' crates/ --include='*.rs'",
    "grep -rn '/' src",
    'rg "~" docs',
    'rg "find / -name" docs',
    "git grep 'find ~ -name'",
    "ls ~ && find . -name x",
    "mdfind -name settings.cfg",
    'echo "find ~ -name x"',
]


def _refusals(
    tmp_path: Path, extension: str, calls: list[tuple[str, dict[str, object]]], platform: str
) -> list[str | None]:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; generated TypeScript behavior requires bun")
    lead, _ = write_pi_mcp_extension("http://localhost:9999/mcp", workspace_path=tmp_path)
    path = lead if extension == "lead" else lead.with_name("ralph_pi_worker_extension.ts")
    harness_path = tmp_path / "harness.ts"
    harness_path.write_text(
        _HARNESS.replace("__PLATFORM__", json.dumps(platform))
        .replace("__EXTENSION__", json.dumps(path.as_posix()))
        .replace("__CALLS__", json.dumps(calls)),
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
    refusals: list[str | None] = json.loads(result.stdout)
    return refusals


@pytest.mark.parametrize("extension", ["lead", "worker"])
def test_a_search_that_macos_would_hold_is_refused_with_a_quick_way(
    tmp_path: Path, extension: str
) -> None:
    calls: list[tuple[str, dict[str, object]]] = [
        *[("bash", {"command": command}) for command in _WAITING],
        ("ctx_execute", {"language": "shell", "code": "find / -name x"}),
    ]

    refusals = _refusals(tmp_path, extension, calls, "darwin")

    assert [call for call, refusal in zip(calls, refusals, strict=True) if not refusal] == []
    assert all("mdfind -name" in str(refusal) for refusal in refusals)


def test_a_search_that_names_its_folder_runs(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, object]]] = [
        ("bash", {"command": command}) for command in _QUICK
    ]

    refusals = _refusals(tmp_path, "worker", calls, "darwin")

    assert [call for call, refusal in zip(calls, refusals, strict=True) if refusal] == []


def test_a_wide_search_runs_where_no_prompt_can_hold_it(tmp_path: Path) -> None:
    refusals = _refusals(tmp_path, "worker", [("bash", {"command": "find / -name x"})], "linux")

    assert refusals == [None]
