from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ralph.agents.parsers.pi import PiParser
from ralph.checked_accessors import as_object_dict, as_object_list, loads_json
from ralph.mcp.transport.pi import write_pi_mcp_extension
from ralph.timeout_defaults import PROVIDER_THROTTLE_GRACE_SECONDS

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_COOLING_DOWN = (
    '429: {{"code":"model_cooldown","message":"All credentials for model zai/glm-5.3-flash are '
    'cooling down (last error: [1302][Rate limit reached for requests])","reset_seconds":{seconds}}}'
)
_FAIR_USE = '429: {"code":"1313","message":"[1313][your request frequency has been limited.]"}'
_USED_UP = '429: {"message":"Rate limit reached for requests: usage limit exceeded (2056)"}'
_OVERLOADED = "503: overloaded"

_HARNESS = """
import extensionFactory from __EXTENSION__;

const pauses: number[] = [];
globalThis.setTimeout = ((done: () => void, ms: number) => {
  pauses.push(ms);
  queueMicrotask(done);
  return 0;
}) as any;

const handlers = new Map<string, Function[]>();
await extensionFactory({
  registerTool() {},
  on(event: string, handler: Function) {
    handlers.set(event, [...(handlers.get(event) ?? []), handler]);
  },
  sendUserMessage() {},
} as any);

const answers = [];
for (const [index, given] of __MESSAGES__.entries()) {
  let message = given;
  for (const handler of handlers.get("message_end") ?? []) {
    message = (await handler({ type: "message_end", message }, {}))?.message ?? message;
  }
  let boundary: any = { entries: [], continue: false };
  const before = pauses.length;
  for (const handler of handlers.get("turn_end") ?? []) {
    const event = { type: "turn_end", message, messageEntryId: `entry-${index}`, ...boundary };
    boundary = { ...boundary, ...((await handler(event, {})) ?? {}) };
  }
  answers.push({ message, ...boundary, pauses: pauses.slice(before) });
}
console.log(JSON.stringify(answers));
"""


def _refused(error: str, content: list[object] | None = None) -> dict[str, object]:
    return {
        "role": "assistant",
        "stopReason": "error",
        "errorMessage": error,
        "content": content or [],
    }


_ANSWERED: dict[str, object] = {"role": "assistant", "stopReason": "stop", "content": []}


def _turns(tmp_path: Path, messages: list[dict[str, object]]) -> list[dict[str, object]]:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; generated TypeScript behavior requires bun")
    lead, _ = write_pi_mcp_extension("http://localhost:9999/mcp", workspace_path=tmp_path)
    worker = lead.with_name("ralph_pi_worker_extension.ts")
    harness = tmp_path / "harness.ts"
    harness.write_text(
        _HARNESS.replace("__EXTENSION__", json.dumps(worker.as_posix())).replace(
            "__MESSAGES__", json.dumps(messages)
        ),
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
    return [as_object_dict(turn) for turn in as_object_list(loads_json(result.stdout))]


def _pause_ms(turn: dict[str, object]) -> float:
    [pause] = as_object_list(turn["pauses"])
    assert isinstance(pause, int | float)
    return pause


def test_a_short_limit_is_waited_out_before_the_turn_ends(tmp_path: Path) -> None:
    [cooling, fair_use] = _turns(
        tmp_path, [_refused(_COOLING_DOWN.format(seconds=20)), _refused(_FAIR_USE)]
    )

    for index, turn in enumerate((cooling, fair_use)):
        assert turn["continue"] is True
        assert turn["entries"] == [
            {"type": "context_edit", "targetId": f"entry-{index}", "replacement": None}
        ]
        assert as_object_dict(turn["message"])["stopReason"] == "stop"
    assert _pause_ms(cooling) >= 20_000


def test_every_other_failure_is_left_to_pi(tmp_path: Path) -> None:
    half_a_call: list[object] = [{"type": "toolCall", "id": "1", "name": "exec", "arguments": {}}]
    given = [
        _refused(_USED_UP),
        _refused(_OVERLOADED),
        _refused(_COOLING_DOWN.format(seconds=7200)),
        _refused(_COOLING_DOWN.format(seconds=1), half_a_call),
        _ANSWERED,
    ]

    turns = _turns(tmp_path, given)

    assert [turn["message"] for turn in turns] == given
    assert not any(turn["continue"] or turn["pauses"] for turn in turns)


def test_a_limit_that_does_not_lift_is_handed_to_pi_until_an_answer_arrives(
    tmp_path: Path,
) -> None:
    refusals = [_refused(_COOLING_DOWN.format(seconds=1))] * 12

    turns = _turns(tmp_path, [*refusals, _ANSWERED, refusals[0]])

    waited = [_pause_ms(turn) for turn in turns[:12] if turn["continue"]]
    assert 3 <= len(waited) < 12
    assert sum(waited) <= PROVIDER_THROTTLE_GRACE_SECONDS * 1000
    assert not any(turn["continue"] for turn in turns[len(waited) : 13])
    assert turns[13]["continue"] is True


def test_the_operator_is_told_that_the_session_waits(tmp_path: Path) -> None:
    [turn] = _turns(tmp_path, [_refused(_COOLING_DOWN.format(seconds=20))])

    line = json.dumps({"type": "message_end", "message": turn["message"]})
    [shown] = list(PiParser().parse(iter([line])))

    assert shown.type == "auto_retry_start"
    assert "cooling down" in shown.content
    assert f"after {round(_pause_ms(turn))}ms" in shown.content
