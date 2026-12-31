from __future__ import annotations

import json
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.protocol.cycle_deadline_env import minutes_left_command
from ralph.mcp.protocol.env import DEV_DEADLINE_EPOCH_ENV, DEV_WARN_EPOCH_ENV
from ralph.mcp.transport.pi import write_pi_mcp_extension

if TYPE_CHECKING:
    from pathlib import Path
RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_first_result_after_the_warning_point_says_how_long_is_left": (
        "an agent misread `date` against the stated clock time and ended its session about 70 minutes too early, so the text now gives one command that prints the minutes left instead of clock times; the test asserts that command"
    ),
    "test_a_result_that_already_carries_the_warning_gets_no_second_one": (
        "an agent misread `date` against the stated clock time and ended its session about 70 minutes too early, so the text now gives one command that prints the minutes left instead of clock times; the test asserts that command"
    ),
    "test_an_old_warning_in_a_log_does_not_replace_the_real_one": (
        "an agent misread `date` against the stated clock time and ended its session about 70 minutes too early, so the text now gives one command that prints the minutes left instead of clock times; the test asserts that command"
    ),
}


pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_NOW = 1_800_000_000
_HARNESS = """
let now = __NOW__ * 1000;
Date.now = () => now;
Object.assign(process.env, __ENV__);
globalThis.fetch = (async (_url: string, init: { body: string }) => {
  const { id } = JSON.parse(init.body);
  return new Response(JSON.stringify({ jsonrpc: "2.0", id, result: { tools: [] } }), {
    headers: { "content-type": "application/json" },
  });
}) as any;
const { default: extensionFactory } = await import(__EXTENSION__);

const handlers: Function[] = [];
await extensionFactory({
  on(event: string, handler: Function) { if (event === "tool_result") handlers.push(handler); },
  sendUserMessage() {},
  registerTool() {},
} as any);
const answers = [];
for (const [secondsLater, text] of __RESULTS__) {
  now = (__NOW__ + secondsLater) * 1000;
  let event = {
    type: "tool_result", toolCallId: "call-1", toolName: "bash", input: {},
    content: [{ type: "text", text }], structuredContent: { kept: true }, isError: false,
  };
  for (const handler of handlers) event = { ...event, ...(await handler(event, {}) ?? {}) };
  answers.push([event.content.map((block) => block.text), event.structuredContent]);
}
console.log(JSON.stringify(answers));
"""


def _results(
    tmp_path: Path,
    results: list[tuple[int, str]],
    *,
    env: dict[str, str],
    extension: str = "lead",
) -> list[list[str]]:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; generated TypeScript behavior requires bun")
    lead, _ = write_pi_mcp_extension("http://localhost:9999/mcp", workspace_path=tmp_path)
    path = lead if extension == "lead" else lead.with_name("ralph_pi_worker_extension.ts")
    harness_path = tmp_path / "harness.ts"
    harness_path.write_text(
        _HARNESS.replace("__NOW__", str(_NOW))
        .replace("__ENV__", json.dumps(env))
        .replace("__EXTENSION__", json.dumps(path.as_posix()))
        .replace("__RESULTS__", json.dumps(results)),
        encoding="utf-8",
    )
    finished = subprocess.run(
        [bun, "run", str(harness_path)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert finished.returncode == 0, finished.stderr
    answers: list[tuple[list[str], object]] = json.loads(finished.stdout)
    assert all(structured == {"kept": True} for _, structured in answers)
    return [texts for texts, _ in answers]


_TIMEBOX = {
    str(DEV_WARN_EPOCH_ENV): repr(_NOW + 600.0),
    str(DEV_DEADLINE_EPOCH_ENV): repr(_NOW + 1800.0),
}


def test_the_first_result_after_the_warning_point_says_how_long_is_left(tmp_path: Path) -> None:
    before, due, later = _results(
        tmp_path, [(599, "early"), (900, "due"), (960, "later")], env=_TIMEBOX
    )

    assert before == ["early"]
    assert due[0] == "due"
    assert "TIMEBOX WARNING" in due[1]
    assert "15 minutes remaining" in due[1]
    assert "tell workers still running to stop" in due[1]
    assert f"run `{minutes_left_command(_NOW + 1800)}`" in due[1]
    assert later == ["later"]


def test_a_result_that_already_carries_the_warning_gets_no_second_one(tmp_path: Path) -> None:
    carried = f"DEVELOPMENT-TIMEBOX WARNING from Ralph: `{minutes_left_command(_NOW + 1800)}`"

    assert _results(tmp_path, [(900, carried), (960, "later")], env=_TIMEBOX) == [
        [carried],
        ["later"],
    ]


def test_an_old_warning_in_a_log_does_not_replace_the_real_one(tmp_path: Path) -> None:
    printed = f"old.log: DEVELOPMENT-TIMEBOX WARNING: `{minutes_left_command(_NOW - 9000)}`"

    ((shown, warning),) = _results(tmp_path, [(900, printed)], env=_TIMEBOX)

    assert shown == printed
    assert minutes_left_command(_NOW + 1800) in warning


def test_a_session_without_a_timebox_is_left_alone(tmp_path: Path) -> None:
    assert _results(tmp_path, [(900, "due")], env={}) == [["due"]]


def test_workers_are_not_told_to_integrate(tmp_path: Path) -> None:
    results = _results(tmp_path, [(900, "due")], env=_TIMEBOX, extension="worker")

    assert results == [["due"]]
