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

const handlers: Function[] = [];
extensionFactory({
  on(event: string, handler: Function) { if (event === "tool_call") handlers.push(handler); },
  sendUserMessage() {},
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


def _refusals(tmp_path: Path, calls: list[tuple[str, dict[str, object]]]) -> list[str | None]:
    bun = shutil.which("bun")
    if bun is None:
        pytest.skip("bun is not installed; generated TypeScript behavior requires bun")
    lead, _ = write_pi_mcp_extension("http://localhost:9999/mcp", workspace_path=tmp_path)
    harness_path = tmp_path / "harness.ts"
    harness_path.write_text(
        _HARNESS.replace(
            "__EXTENSION__", json.dumps(lead.with_name("ralph_pi_worker_extension.ts").as_posix())
        ).replace("__CALLS__", json.dumps(calls)),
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


def test_commands_that_revert_files_in_the_shared_tree_are_refused(tmp_path: Path) -> None:
    commands = [
        "git checkout -- a.gd",
        'cd "/repo" && for f in a.gd b.gd; do cp "$f" bak/; git checkout -- "$f"; done',
        "git checkout HEAD~1 -- a.gd",
        "git restore a.gd",
        "git stash",
        "git stash push -u && make check; git stash pop",
        "git reset --hard",
        "git clean -fd",
        "git diff --name-only | xargs git checkout --",
    ]

    refusals = _refusals(
        tmp_path,
        [
            *[("bash", {"command": command}) for command in commands],
            ("ctx_execute", {"language": "shell", "code": "git stash"}),
        ],
    )

    allowed = [
        call for call, refusal in zip([*commands, "code"], refusals, strict=True) if not refusal
    ]
    assert allowed == []
    assert all("git worktree add" in str(refusal) for refusal in refusals)


def test_reading_git_and_working_in_a_separate_worktree_stay_possible(tmp_path: Path) -> None:
    commands = [
        "git status --short && git diff --stat",
        "git show HEAD:a.gd > .agent/scratch/a.gd",
        "git stash list",
        "git worktree add --detach .agent/scratch/base HEAD",
        "git -C .agent/scratch/base checkout HEAD~1",
        "git grep 'git stash'",
        "git reset -q a.gd",
        "make check",
    ]

    calls = [("bash", {"command": command}) for command in commands]

    assert _refusals(tmp_path, [*calls, ("read", {"path": "a.gd"})]) == [None] * 9
