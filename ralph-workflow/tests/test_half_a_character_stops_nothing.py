from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.agents.invoke import (
    AgentInactivityTimeoutError,
    AgentInvocationError,
    BuildCommandOptions,
    build_command,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport, JsonParserType
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.display.log_sink import make_sanitizing_log_sink
from ralph.display.parallel_display import ParallelDisplay, emit_activity_line
from ralph.display.raw_overflow import RawOverflowLog
from ralph.display.record_writer import RenderedRecordWriter
from ralph.logging_worker_sink import bind_worker_sink, remove_worker_sink
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.markdown import Diagnostic
from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.explore.store import ExploreStore
from ralph.mcp.tools.coordination import InvalidParamsError, ToolError
from ralph.mcp.tools.md_artifact import handle_submit_md_artifact, handle_verify_md_artifact
from ralph.mcp.tools.workspace import (
    WORKSPACE_EDIT_CAPABILITY,
    WORKSPACE_WRITE_EPHEMERAL_CAPABILITY,
    WORKSPACE_WRITE_TRACKED_CAPABILITY,
    handle_append_file,
    handle_edit_file,
    handle_write_file,
)
from ralph.phases.required_artifacts import (
    build_retry_hint,
    build_validation_retry_hint,
    retry_hint_path,
)
from ralph.pipeline import checkpoint, runner
from ralph.pipeline.agent_recovery_input import AgentRecoveryInput
from ralph.pipeline.auto_integrate_record import IntegrationRecord, read_record, write_record
from ralph.pipeline.effect_executor import build_agent_recovery_plan, execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.fan_out import write_parallel_summary_handoff
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.prompts.debug_dump import dump_rendered_prompt
from ralph.workspace import FsWorkspace, WorkspaceScope
from tests._pipeline_deps_factory import _FakeBridge as FakeBridge
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._tool_artifact_2_helper_mocksession import MockSession as ArtifactSession
from tests.mock_session import MockSession

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from ralph.mcp.tools.coordination import ToolResult

_HALF = "\ud83d"


def _terminal(encoding: str = "utf-8") -> tuple[io.BytesIO, io.TextIOWrapper]:
    screen = io.BytesIO()
    return screen, io.TextIOWrapper(screen, encoding=encoding, write_through=True)


def _run_agent(
    root: Path, lines: Iterator[str], parser: JsonParserType = JsonParserType.GENERIC
) -> tuple[object, str]:
    screen, stream = _terminal()
    context = make_display_context(output_stream=stream, env={"NO_COLOR": "1", "COLUMNS": "160"})
    display = ParallelDisplay(context, workspace_root=root)
    prompt = root / "prompt.md"
    prompt.write_text("Do the work.")
    deps = make_test_pipeline_deps(
        display_context=context,
        bridge=FakeBridge(),
        registry_factory=lambda _config: SimpleNamespace(
            get=lambda _name: AgentConfig(cmd="fake-agent", json_parser=parser)
        ),
        phase_prompt_materializer=lambda *_args, **_kwargs: str(prompt),
        master_prompt_materializer=lambda *_args, **_kwargs: str(prompt),
    )
    event = execute_agent_effect(
        InvokeAgentEffect(agent_name="dev", phase="planning", prompt_file=str(prompt)),
        UnifiedConfig(),
        deps,
        WorkspaceScope(root),
        display=display,
        display_context=context,
        state=PipelineState(phase="planning"),
        invoke_agent=lambda *_args, **_kwargs: lines,
        agent_invocation_error=AgentInvocationError,
        attempt_finalizer=None,
    )
    display.flush_blocks()
    return event, screen.getvalue().decode()


def test_an_agent_line_with_half_a_character_is_shown_and_the_run_reads_on(tmp_path: Path) -> None:
    plan = tmp_path / ".agent" / "artifacts" / "plan.md"

    def lines() -> Iterator[str]:
        yield '{"content": "half \\ud83d of it\\n"}\n'
        yield '{"content": "the last line\\n"}\n'
        plan.parent.mkdir(parents=True)
        plan.write_text("---\ntype: plan\n---\n## Summary\nNoop plan\n")

    event, shown = _run_agent(tmp_path, lines())

    assert event is PipelineEvent.AGENT_SUCCESS
    assert "half \\ud83d of it" in shown
    assert "the last line" in shown


@pytest.mark.parametrize(
    ("encoding", "text", "shown"),
    [
        ("utf-8", f"a {_HALF} b", "a \\ud83d b"),
        ("ascii", "taking pictures…", "taking pictures\\u2026"),
        ("latin-1", "größer → fertig", "größer \\u2192 fertig"),
    ],
)
def test_the_pane_shows_what_it_cannot_print_as_an_escape(
    encoding: str, text: str, shown: str
) -> None:
    screen, stream = _terminal(encoding)
    context = make_display_context(output_stream=stream, env={"COLUMNS": "160"})
    log = make_sanitizing_log_sink(context)

    emit_activity_line(ParallelDisplay(context), None, text)
    log(text)
    log("the next log line")

    printed = screen.getvalue().decode(encoding)
    assert printed.count(shown) == 2
    assert "the next log line" in printed
    assert stream.encoding == encoding


def test_a_stream_that_cannot_be_reconfigured_still_works() -> None:
    stream = io.StringIO()

    emit_activity_line(
        ParallelDisplay(make_display_context(output_stream=stream, env={})), None, "plain"
    )

    assert "plain" in stream.getvalue()


def test_the_logs_keep_the_line_and_the_lines_after_it(tmp_path: Path) -> None:
    raw = RawOverflowLog(tmp_path, "dev")
    rendered = RenderedRecordWriter(tmp_path, "dev")
    worker = bind_worker_sink("dev", tmp_path)
    for text in (f"half {_HALF}", "next"):
        raw.append(text)
        rendered.append(SimpleNamespace(body=text))
        logger.bind(unit_id="dev").info(text)
    raw.flush()
    rendered.flush()
    remove_worker_sink(worker)

    for path in (raw.path, rendered.path, worker.log_path):
        kept = path.read_text()
        assert "half \\ud83d" in kept
        assert "next" in kept


def test_the_checkpoint_is_saved_and_can_be_resumed(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.json"
    state = PipelineState(phase="development", last_error=f"agent said {_HALF}")

    checkpoint.save(state, path)

    resumed = checkpoint.load(path)
    assert resumed is not None
    assert (resumed.phase, resumed.last_error) == ("development", "agent said \ufffd")


def test_a_text_that_cannot_be_saved_leaves_the_old_file_alone(tmp_path: Path) -> None:
    path = tmp_path / "notes.md"
    path.write_text("old")

    with pytest.raises(UnicodeEncodeError):
        DEFAULT_FILE_BACKEND.write_text(path, f"new {_HALF}")

    assert path.read_text() == "old"


def _refusal(tool: Callable[[], object]) -> str:
    try:
        tool()
    except (ToolError, InvalidParamsError) as exc:
        return str(exc)
    return "accepted"


def _workspace_tools(workspace: FsWorkspace, text: str) -> dict[str, Callable[[], object]]:
    return {
        "write_file": lambda: handle_write_file(
            MockSession(WORKSPACE_WRITE_EPHEMERAL_CAPABILITY, WORKSPACE_WRITE_TRACKED_CAPABILITY),
            workspace,
            {"path": "app.py", "content": text},
        ),
        "edit_file": lambda: handle_edit_file(
            MockSession(WORKSPACE_EDIT_CAPABILITY),
            workspace,
            {"path": "app.py", "edits": [{"oldText": "old", "newText": text}]},
        ),
        "append_file": lambda: handle_append_file(
            MockSession(WORKSPACE_EDIT_CAPABILITY),
            workspace,
            {"path": "app.py", "content": text},
        ),
    }


@pytest.mark.parametrize("tool", ["write_file", "edit_file", "append_file"])
def test_a_refused_write_leaves_the_file_as_it_was_and_says_what_to_do(
    tool: str, tmp_path: Path
) -> None:
    source = tmp_path / "app.py"
    before = "x = 'old'\r\ny = 'größer'\n".encode()
    source.write_bytes(before)

    refusal = _refusal(_workspace_tools(FsWorkspace(tmp_path), f"first\nab{_HALF}")[tool])

    assert source.read_bytes() == before
    assert "half a character (\\ud83d) at line 2, column 3" in refusal
    assert "Send the text again without it" in refusal


@pytest.mark.parametrize("kind", ["plan", "development_result"])
@pytest.mark.parametrize("tool", [handle_submit_md_artifact, handle_verify_md_artifact])
def test_a_document_is_refused_with_the_place(
    tool: Callable[..., ToolResult], kind: str, tmp_path: Path
) -> None:
    params: dict[str, object] = {"artifact_type": kind, "content": f"first\nab{_HALF}"}
    try:
        result = tool(ArtifactSession(), FsWorkspace(tmp_path), params)
        assert result.is_error
        refusal = json.loads(result.content[0].text)["diagnostics"][0]["message"]
    except InvalidParamsError as exc:
        refusal = str(exc)

    assert "half a character (\\ud83d) at line 2, column 3" in refusal
    assert list(tmp_path.iterdir()) == []


def test_the_retry_prompt_carries_what_the_failed_agent_said(tmp_path: Path) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Do the work.")

    plan = build_agent_recovery_plan(
        AgentRecoveryInput(
            exc=AgentInactivityTimeoutError("dev", 300.0, parsed_output=[f"half {_HALF} of it"]),
            attempt_index=0,
            max_recovery_attempts=3,
            effect=InvokeAgentEffect(
                agent_name="dev", phase="development", prompt_file=str(prompt)
            ),
            workspace_root=tmp_path,
            raw_output=[],
            rendered_output=[f"half {_HALF} of it"],
            extracted_session_id=None,
            inactivity_error_type=AgentInactivityTimeoutError,
            clock=FakeClock(),
        )
    )

    assert plan is not None
    assert "half \ufffd of it" in Path(plan.prompt_file).read_text()


def test_a_rejection_that_names_a_broken_file_name_reaches_the_developer(tmp_path: Path) -> None:
    state = PipelineState(
        phase="development",
        last_review_rejection_reason="too large: gr\udcf6sse.bin",
        rejected_work_kept=True,
        rollback_ref="refs/ralph/proposals/run/1",
    )
    policy = load_policy(Path(__file__).parents[1] / "ralph" / "policy" / "defaults").pipeline

    runner.execute_pending_rollback(state, tmp_path, policy)

    hint = tmp_path / retry_hint_path("development", pipeline_policy=policy)
    assert "too large: gr\ufffdsse.bin" in hint.read_text()


_LONG = f"line {_HALF}\n" * 300


def _message(role: str, block: dict[str, object]) -> dict[str, object]:
    return {"type": role, "message": {"role": role, "content": [block]}}


def _assistant(name: str, tool_input: dict[str, str]) -> dict[str, object]:
    return _message("assistant", {"type": "tool_use", "id": "1", "name": name, "input": tool_input})


def _result(text: str) -> dict[str, object]:
    return _message("user", {"type": "tool_result", "tool_use_id": "1", "content": text})


@pytest.mark.parametrize(
    "said",
    [
        [_message("assistant", {"type": "text", "text": _LONG})],
        [_assistant("Edit", {"file_path": "a.py", "old_string": _LONG, "new_string": f"{_LONG}z"})],
        [_assistant("Write", {"file_path": "a.py", "content": _LONG})],
        [_result(_LONG)],
        [_result(f"same {_HALF}")] * 5,
    ],
    ids=["text", "edit", "write", "result", "repeated result"],
)
def test_long_text_with_half_a_character_does_not_end_the_agent(
    said: list[dict[str, object]], tmp_path: Path
) -> None:
    def lines() -> Iterator[str]:
        for entry in [*said, _assistant("Read", {"file_path": "the_last_call.py"})]:
            yield f"{json.dumps(entry)}\n"
        plan = tmp_path / ".agent" / "artifacts" / "plan.md"
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text("---\ntype: plan\n---\n## Summary\nNoop\n")

    event, shown = _run_agent(tmp_path, lines(), JsonParserType.CLAUDE)

    assert event == PipelineEvent.AGENT_SUCCESS
    assert "the_last_call.py" in shown


def test_long_text_reaches_the_checkpoint_the_prompt_and_the_hints(tmp_path: Path) -> None:
    clean = _LONG.replace(_HALF, "\ufffd")
    path = tmp_path / "checkpoint.json"
    checkpoint.save(PipelineState(phase="development", last_error=_LONG), path)
    loaded = checkpoint.load(path)
    assert loaded is not None
    assert loaded.last_error == clean

    prompt = dump_rendered_prompt(FsWorkspace(tmp_path), "development", _LONG)
    assert (tmp_path / prompt).read_text() == clean

    assert "line \ufffd" in build_retry_hint("development", _LONG)
    summary = {"workers": [{"unit_id": "a", "final_message": _LONG}]}
    handoff = write_parallel_summary_handoff(tmp_path, summary)
    assert handoff is not None
    assert "line \ufffd" in (tmp_path / handoff).read_text()


def test_a_diagnostic_with_half_a_character_can_be_written_as_a_hint(tmp_path: Path) -> None:
    said = Diagnostic(line=1, section=None, rule_id="SPEC001", message=_HALF, severity="error")

    FsWorkspace(tmp_path).write("hint.md", build_validation_retry_hint("issues", [said]))

    assert "SPEC001" in (tmp_path / "hint.md").read_text()


def test_the_integration_record_keeps_the_error_and_the_file_names(tmp_path: Path) -> None:
    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="a",
        pre_target_sha="b",
        repair_last_error=_LONG,
        resolving_paths=("gr\udcf6sse.py",),
    )

    write_record(tmp_path, record)

    assert read_record(tmp_path) == record


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS refuses names that are not UTF-8")
@pytest.mark.parametrize("mode", ["full", "incremental"])
def test_broken_file_names_do_not_stop_the_index_and_are_reported_once(
    tmp_path: Path, mode: str
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    for name in ("ok.py", "gr\udcf6sse.py", "h\udcf6he.py"):
        (root / name).write_text("x = 1\n")
    store = ExploreStore(tmp_path / "index")
    said: list[str] = []
    sink = logger.add(said.append, level="WARNING", format="{message}")
    try:
        built = reindex(store, root, options=ReindexOptions(mode=mode))
        reindex(store, root)
    finally:
        logger.remove(sink)

    assert (built.status, built.changed_files) == ("ok", ("ok.py",))
    assert [line for line in said if "left out" in line] == [
        "Search index: 2 files or folders are left out because their names are not valid UTF-8, "
        "for example 'gr\\udcf6sse.py'. grep_files still searches them.\n"
    ]


def test_the_title_of_a_picture_with_half_a_character_can_be_sent_in_a_prompt(
    tmp_path: Path,
) -> None:
    prompt = tmp_path / "task_prompt.md"
    prompt.write_text("Do the work.")
    picture = {"modality": "image", "title": _HALF, "uri": "ralph://media/1"}
    (tmp_path / "task_multimodal_handoff.json").write_text(json.dumps({"artifacts": [picture]}))

    command = build_command(
        AgentConfig(cmd="agy", transport=AgentTransport.AGY),
        str(prompt),
        options=BuildCommandOptions(workspace_path=tmp_path),
    )

    assert "[image] \ufffd" in command[-1]
    assert command[-1].encode()
