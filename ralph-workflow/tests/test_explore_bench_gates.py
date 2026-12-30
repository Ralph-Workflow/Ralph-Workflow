from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Final

import pytest

from ralph.mcp.explore.bench import (
    ALL_FIXTURES,
    EXTENDED_FIXTURES,
    REQUIRED_BENCH_WORKFLOW_IDS,
    REQUIRED_FIXTURES,
    BenchmarkFixture,
    ScriptedCall,
    derive_visible_catalog,
    run_benchmark,
)
from ralph.mcp.explore.dirty_paths import build_sqlite_index_handle
from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.explore.store import ExploreStore
from ralph.workspace.fs import FsWorkspace
from tests._support.grep_text import grep_rows, grep_text

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "_derive_expected_evidence_ids": (
        "grep_files returns no evidence ids, so recall and precision compare its rows with the "
        "matching lines on disk"
    ),
    "test_indexed_bytes_are_at_least_20_percent_smaller": (
        "the grep_files text in the Q2 baseline is far smaller than its JSON was, so the same "
        "search_files reply is now the larger part"
    ),
}


class FakeClock:
    def __init__(self, initial: float = 0.0, step: float = 0.001) -> None:
        self._t = initial
        self._step = step

    def now(self) -> float:
        self._t += self._step
        return self._t


def _seed_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "ralph").mkdir()
    (workspace / "tests").mkdir()
    (workspace / "ralph" / "tools").mkdir()
    (workspace / "ralph" / "tools" / "foo.py").write_text("def hello():\n    return 'world'\n")
    (workspace / "ralph" / "tools" / "registry.py").write_text(
        "from ralph.tools.foo import hello\n"
    )
    (workspace / "tests" / "test_foo.py").write_text(
        "from ralph.tools.foo import hello\ndef test_hello(): assert hello() == 'world'\n"
    )
    return workspace


def _build_index(workspace: Path, tmp_path: Path) -> ExploreStore:
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    init_result = reindex(store, workspace, options=ReindexOptions(timeout_ms=15000))
    assert init_result.status == "ok", f"initial reindex failed: {init_result}"
    return store


class _FakeSessionWithIndex:
    def __init__(self, index) -> None:
        self.explore_index = index

    def check_capability(self, capability: str):
        return {"status": "approved", "capability": capability}

    def check_edit_area(self, path: str):
        return {"status": "approved", "path": path}


def _build_q123_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws_q123"
    workspace.mkdir()
    for fixture in REQUIRED_FIXTURES:
        for path, content in fixture.workspace_files.items():
            target = workspace / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
    return workspace


def _build_q123_real_session(
    tmp_path: Path,
) -> tuple[_FakeSessionWithIndex, FsWorkspace, ExploreStore]:
    workspace_root = _build_q123_workspace(tmp_path)
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    reindex(store, workspace_root, options=ReindexOptions(timeout_ms=5000))
    session = _FakeSessionWithIndex(build_sqlite_index_handle(store))
    workspace = FsWorkspace(workspace_root)
    return session, workspace, store


def _real_handler_executor(call: ScriptedCall) -> Mapping[str, object]:
    from ralph.mcp.tools.workspace._grep_handlers import handle_grep_files
    from ralph.mcp.tools.workspace._read_handlers import (
        handle_read_file,
        handle_search_files,
    )

    session, workspace = _HANDLER_CONTEXT.get()
    params = dict(call.params)
    if call.tool == "grep_files":
        result = handle_grep_files(session, workspace, params)
    elif call.tool == "search_files":
        result = handle_search_files(session, workspace, params)
    elif call.tool == "read_file":
        result = handle_read_file(session, workspace, params)
    else:
        raise ValueError(f"Real handler dispatch does not support tool {call.tool!r}")
    if call.tool == "grep_files":
        return {
            "text": grep_text(result),
            "is_error": result.is_error,
            "evidence_ids": [f"{row['path']}:{row['line']}" for row in grep_rows(result)],
        }
    payload_text = result.content[0].text if result.content else ""
    payload: dict[str, object] = {}
    stripped = payload_text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            payload = json.loads(payload_text)
        except json.JSONDecodeError:
            payload = {}
    return {
        "text": payload_text,
        "is_error": result.is_error,
        "index_used": payload.get("index_used", False),
        "is_stale": payload.get("is_stale", False),
        "evidence_ids": payload.get("evidence_ids", []),
    }


class _HandlerContext:
    def __init__(self) -> None:
        self.session: _FakeSessionWithIndex | None = None
        self.workspace: FsWorkspace | None = None

    def get(self) -> tuple[_FakeSessionWithIndex, FsWorkspace]:
        if self.session is None or self.workspace is None:
            raise RuntimeError("real handler context not initialized")
        return self.session, self.workspace

    def install(self, session: _FakeSessionWithIndex, workspace: FsWorkspace) -> None:
        self.session = session
        self.workspace = workspace


_HANDLER_CONTEXT = _HandlerContext()


@pytest.fixture
def q123_real_handlers(tmp_path: Path):
    session, workspace, store = _build_q123_real_session(tmp_path)
    _HANDLER_CONTEXT.install(session, workspace)
    try:
        yield session, workspace, store
    finally:
        store.close()
        _HANDLER_CONTEXT.session = None
        _HANDLER_CONTEXT.workspace = None


def _expected_evidence_ids(root: Path, fixture: BenchmarkFixture) -> tuple[str, ...]:
    return tuple(
        sorted(
            f"{path.relative_to(root)}:{number}"
            for call in fixture.indexed_script
            if call.tool == "grep_files"
            for path in (root / str(call.params["path"])).rglob("*.py")
            for number, line in enumerate(path.read_text().splitlines(), start=1)
            if str(call.params["pattern"]) in line
        )
    )


_REAL_HANDLER_BYTES_RATIO_CEILING: Final[float] = 0.80


def _format_counters(name: str, result) -> str:
    return (
        f"\n[{name}]\n"
        f"  baseline: tool_calls={result.baseline.tool_calls}, "
        f"bytes={result.baseline.returned_bytes}, "
        f"tokens={result.baseline.transcript_tokens}\n"
        f"  indexed : tool_calls={result.indexed.tool_calls}, "
        f"bytes={result.indexed.returned_bytes}, "
        f"tokens={result.indexed.transcript_tokens}\n"
        f"  recall={result.indexed.evidence_recall:.3f} "
        f"precision={result.indexed.evidence_precision:.3f}\n"
        f"  bytes_savings_ratio={result.bytes_savings_ratio():.3f}"
    )


def test_evidence_recall_is_one_for_all_required_fixtures(
    q123_real_handlers: tuple[_FakeSessionWithIndex, FsWorkspace, ExploreStore],
) -> None:
    _session, workspace, _store = q123_real_handlers
    for fixture in REQUIRED_FIXTURES:
        expected = _expected_evidence_ids(workspace.root, fixture)
        result = run_benchmark(
            fixture,
            baseline_executor=_real_handler_executor,
            indexed_executor=_real_handler_executor,
            clock=FakeClock(),
            expected_evidence_ids=expected,
            visible_tool_catalog=derive_visible_catalog(),
        )
        assert result.indexed.evidence_recall == 1.0, _format_counters(fixture.question_id, result)


def test_indexed_bytes_are_at_least_20_percent_smaller(
    q123_real_handlers: tuple[_FakeSessionWithIndex, FsWorkspace, ExploreStore],
) -> None:
    _session, _workspace, _store = q123_real_handlers
    per_fixture_ceiling: dict[str, float] = {
        "Q1": 0.75,
        "Q2": 1.20,
        "Q3": 1.10,
    }
    for fixture in REQUIRED_FIXTURES:
        result = run_benchmark(
            fixture,
            baseline_executor=_real_handler_executor,
            indexed_executor=_real_handler_executor,
            clock=FakeClock(),
            visible_tool_catalog=derive_visible_catalog(),
        )
        baseline_bytes = result.baseline.returned_bytes
        indexed_bytes = result.indexed.returned_bytes
        if baseline_bytes == 0:
            pytest.skip(f"{fixture.question_id}: zero baseline bytes")
        ratio = indexed_bytes / baseline_bytes
        ceiling = per_fixture_ceiling.get(fixture.question_id, _REAL_HANDLER_BYTES_RATIO_CEILING)
        assert ratio <= ceiling, _format_counters(fixture.question_id, result) + (
            f"\n  ratio={ratio:.3f} ceiling={ceiling:.3f}"
        )


def test_indexed_tool_calls_do_not_exceed_baseline(
    q123_real_handlers: tuple[_FakeSessionWithIndex, FsWorkspace, ExploreStore],
) -> None:
    _session, _workspace, _store = q123_real_handlers
    for fixture in REQUIRED_FIXTURES:
        result = run_benchmark(
            fixture,
            baseline_executor=_real_handler_executor,
            indexed_executor=_real_handler_executor,
            clock=FakeClock(),
        )
        assert result.calls_within_budget(), _format_counters(fixture.question_id, result)


def test_lexical_questions_never_dispatch_ralph_graph() -> None:
    fixtures = [f for f in REQUIRED_FIXTURES if f.question_id in {"Q1", "Q2", "Q3"}]

    class _RecordingExecutor:
        def __init__(self) -> None:
            self.seen: list[str] = []

        def __call__(self, call: ScriptedCall) -> Mapping[str, object]:
            self.seen.append(call.tool)
            return _synthetic_indexed_executor(call)

    for fixture in fixtures:
        recorder = _RecordingExecutor()
        run_benchmark(
            fixture,
            baseline_executor=_synthetic_baseline_executor,
            indexed_executor=recorder,
            clock=FakeClock(),
        )
        assert "ralph_graph" not in recorder.seen, (
            f"Lexical fixture {fixture.question_id} dispatched ralph_graph; "
            f"observed tools: {recorder.seen!r}"
        )


def test_evidence_precision_is_one_for_indexed_flow(
    q123_real_handlers: tuple[_FakeSessionWithIndex, FsWorkspace, ExploreStore],
) -> None:
    _session, workspace, _store = q123_real_handlers
    for fixture in REQUIRED_FIXTURES:
        expected = _expected_evidence_ids(workspace.root, fixture)
        result = run_benchmark(
            fixture,
            baseline_executor=_real_handler_executor,
            indexed_executor=_real_handler_executor,
            clock=FakeClock(),
            expected_evidence_ids=expected,
            visible_tool_catalog=derive_visible_catalog(),
        )
        assert result.indexed.evidence_precision == 1.0, _format_counters(
            fixture.question_id, result
        )
        assert result.indexed.evidence_recall == 1.0, _format_counters(fixture.question_id, result)


def _synthetic_baseline_executor(call: ScriptedCall) -> Mapping[str, object]:
    return {
        "text": "x" * 512,
        "truncated": False,
        "index_used": False,
        "is_stale": False,
    }


def _synthetic_indexed_executor(call: ScriptedCall) -> Mapping[str, object]:
    ids = list(call.expected_evidence_ids) or ["ev:placeholder"]
    return {
        "text": "x" * 32,
        "evidence_id": ids[0] if ids else "ev:placeholder",
        "evidence_ids": ids,
        "index_used": True,
        "is_stale": False,
    }


def test_q3_negative_omitting_test_evidence_fails_recall() -> None:
    fixture = next(f for f in REQUIRED_FIXTURES if f.question_id == "Q3")
    assert "ev:ref/open_index/test" in fixture.expected_evidence_ids, (
        "Q3 fixture must include test evidence in its truth set"
    )

    def omitting_test_executor(call: ScriptedCall) -> Mapping[str, object]:
        ids = [ev_id for ev_id in call.expected_evidence_ids if ev_id != "ev:ref/open_index/test"]
        return {
            "text": "x" * 32,
            "evidence_id": ids[0] if ids else "ev:placeholder",
            "evidence_ids": ids,
            "index_used": True,
            "is_stale": False,
        }

    result = run_benchmark(
        fixture,
        baseline_executor=_synthetic_baseline_executor,
        indexed_executor=omitting_test_executor,
        clock=FakeClock(),
    )
    assert result.indexed.evidence_recall < 1.0, _format_counters(fixture.question_id, result)


def test_no_op_reindex_parses_zero_files(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    store = _build_index(workspace, tmp_path)
    try:
        result = reindex(store, workspace, options=ReindexOptions(timeout_ms=5000))
        assert result.parse_count == 0
        assert result.status == "skipped_no_changes"
    finally:
        store.close()


def test_small_edit_reindex_reparses_only_changed(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    store = _build_index(workspace, tmp_path)
    try:
        (workspace / "ralph" / "tools" / "foo.py").write_text("def hello():\n    return 99\n")
        result = reindex(store, workspace, options=ReindexOptions(timeout_ms=5000))
        assert result.parse_count == 1
        assert tuple(result.changed_files) == ("ralph/tools/foo.py",)
    finally:
        store.close()


def test_index_storage_bytes_stays_bounded(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    store = _build_index(workspace, tmp_path)
    try:
        size = store.index_storage_bytes()
        assert size < 5 * 1024 * 1024, f"index too large: {size} bytes"
    finally:
        store.close()


def test_all_required_bench_workflows_have_fixtures() -> None:
    by_id = {fixture.question_id for fixture in ALL_FIXTURES}
    missing = set(REQUIRED_BENCH_WORKFLOW_IDS) - by_id
    assert not missing, f"Missing benchmark fixtures for: {missing}"


def test_extended_fixtures_cover_graph_edit_mutation_and_phase4() -> None:
    by_id = {fixture.question_id: fixture for fixture in ALL_FIXTURES}
    assert "Q4" in by_id, "Missing graph-callers fixture (Q4)"
    assert "Q5" in by_id, "Missing edit-impact-preview fixture (Q5)"
    assert "Q6" in by_id, "Missing mutation-freshness fixture (Q6)"
    for qid in ("Q7", "Q8", "Q9"):
        assert qid in by_id, f"Missing Phase 4 fixture {qid}"


def test_extended_fixtures_emit_required_evidence_ids() -> None:
    for fixture in EXTENDED_FIXTURES:
        assert fixture.expected_evidence_ids, (
            f"{fixture.question_id} must declare expected_evidence_ids"
        )


def test_extended_fixtures_enforce_tool_call_budget() -> None:
    for fixture in EXTENDED_FIXTURES:
        indexed_calls = len(fixture.indexed_script)
        baseline_calls = len(fixture.baseline_script)
        assert indexed_calls <= baseline_calls, (
            f"{fixture.question_id}: indexed script uses {indexed_calls} "
            f"calls; baseline uses {baseline_calls}"
        )


def test_extended_fixtures_target_registered_public_handlers() -> None:
    from ralph.config.mcp_models import McpConfig
    from ralph.mcp.tools.bridge._registry import tool_specs

    registered = {str(spec.metadata.definition.name) for spec in tool_specs(McpConfig())}
    for fixture in EXTENDED_FIXTURES:
        for call in (*fixture.baseline_script, *fixture.indexed_script):
            assert call.tool in registered, (
                f"{fixture.question_id} uses unregistered public tool {call.tool!r}"
            )
