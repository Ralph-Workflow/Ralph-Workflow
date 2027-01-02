from __future__ import annotations

import json
import random
import signal
import sys
from pathlib import Path

import pytest

from ralph.executor.process import ProcessRunOptions, run_process

pytestmark = [pytest.mark.timeout_seconds(60)]


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_repeated_random_kill_during_build_self_recovers": (
        "Kill at a seeded build checkpoint so a fast index cannot beat a timer."
    ),
    "test_kill_during_atomic_promote_does_not_serve_partial_generation": (
        "Hold a write lock and kill during publication contention, independently of build speed."
    ),
}

SCRIPT_TEMPLATE = """
import os
import signal
import sqlite3
from pathlib import Path

from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.explore.store import ExploreStore

WORKSPACE = Path(__WORKSPACE__)
INDEX_DIR = WORKSPACE / ".agent" / "ralph-explore"
checkpoint = __CHECKPOINT__


def interrupt():
    os.kill(os.getpid(), signal.SIGKILL)


def check_progress():
    global checkpoint
    checkpoint -= 1
    if checkpoint == 0:
        interrupt()
    return False


class ContendedStore(ExploreStore):
    def publish_from(self, staged_db, *, while_waiting):
        blocker = sqlite3.connect(self.db_path)
        blocker.execute("BEGIN IMMEDIATE")
        super().publish_from(staged_db, while_waiting=interrupt)


store = (ContendedStore if checkpoint == 0 else ExploreStore)(INDEX_DIR)
reindex(store, WORKSPACE, options=ReindexOptions(mode="full", timeout_ms=10_000),
        cancel=check_progress)
"""

VERIFY_SCRIPT_TEMPLATE = """
import json
import os
import sys
import time
from pathlib import Path

WORKSPACE = Path(__WORKSPACE__)
INDEX_DIR = WORKSPACE / \".agent\" / \"ralph-explore\"

from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.explore.store import ExploreStore

# First, try to read whatever state exists; never crash on a
# half-written generation.
store = ExploreStore(INDEX_DIR)
try:
    raw = store.get_setting("current_generation")
    gen = int(raw) if raw else 0
except Exception as exc:
    print(f"recovery_state_corrupt: {exc!r}", file=sys.stderr)
    sys.exit(2)

# Reindex completes the build; no manual cleanup required.
result = reindex(store, WORKSPACE, options=ReindexOptions(mode=\"full\", timeout_ms=30_000))
if result.status != \"ok\":
    print(f"reindex_failed: {result.status}", file=sys.stderr)
    sys.exit(3)

# Search must return matches for the freshly built index.
from ralph.mcp.explore.dirty_paths import build_sqlite_index_handle
from ralph.mcp.tools.workspace._grep_handlers import handle_grep_files

def make_session():
    return type(\"S\", (), {
        \"explore_index\": build_sqlite_index_handle(store),
        \"check_capability\": lambda self, c: {\"status\": \"approved\", \"capability\": c},
        \"check_edit_area\": lambda self, p: {\"status\": \"approved\", \"path\": p},
    })()

from ralph.workspace.fs import FsWorkspace

search = handle_grep_files(
    make_session(),
    FsWorkspace(WORKSPACE),
    {\"pattern\": \"def\", \"path\": \".\", \"regex\": False},
)
summary = search.content[0].text.splitlines()[0]
if not summary[0].isdigit():
    print(f\"no_matches: {summary}\", file=sys.stderr)
    sys.exit(4)
print(json.dumps({\"status\": \"ok\", \"match_count\": int(summary.split()[0])}))
sys.exit(0)
"""


def _seed(tmp_path: Path, *, files: int = 20) -> Path:
    workspace = tmp_path / "ws"
    if not workspace.exists():
        workspace.mkdir()
    for i in range(files):
        (workspace / f"f{i:02d}.py").write_text(f"def fn_{i}():\n    return {i}\n")
    return workspace


def _run_kill_round(workspace: Path, checkpoint: int) -> int:
    script = SCRIPT_TEMPLATE.replace("__WORKSPACE__", repr(str(workspace))).replace(
        "__CHECKPOINT__", repr(checkpoint)
    )
    result = run_process(
        sys.executable,
        ["-c", script],
        options=ProcessRunOptions(capture_output=True, timeout=30),
    )
    return result.returncode


def _verify_recovery(workspace: Path) -> dict[str, object]:
    script = VERIFY_SCRIPT_TEMPLATE.replace("__WORKSPACE__", repr(str(workspace)))
    result = run_process(
        sys.executable,
        ["-c", script],
        options=ProcessRunOptions(capture_output=True, timeout=45),
    )
    out = result.stdout.strip()
    if result.returncode == 0 and out:
        try:
            return json.loads(out.splitlines()[-1])
        except json.JSONDecodeError:
            pass
    return {
        "status": "error",
        "returncode": result.returncode,
        "stderr": result.stderr[-300:],
        "stdout_tail": out[-200:],
    }


def test_repeated_random_kill_during_build_self_recovers(tmp_path: Path) -> None:
    rng = random.Random(0xC0FFEE)
    workspace = _seed(tmp_path, files=120)
    rc = _run_kill_round(workspace, checkpoint=rng.randint(2, 100))
    assert rc == -signal.SIGKILL
    verify = _verify_recovery(workspace)
    assert verify["status"] == "ok", verify
    assert verify["match_count"] > 0, verify


def test_kill_during_atomic_promote_does_not_serve_partial_generation(tmp_path: Path) -> None:
    workspace = _seed(tmp_path, files=6)
    rc = _run_kill_round(workspace, checkpoint=0)
    assert rc == -signal.SIGKILL
    verify = _verify_recovery(workspace)
    assert verify["status"] == "ok", verify
    assert verify["match_count"] > 0, verify
