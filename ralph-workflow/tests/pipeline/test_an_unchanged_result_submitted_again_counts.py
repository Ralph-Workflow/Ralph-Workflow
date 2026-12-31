from __future__ import annotations

import errno
import os
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke import AgentInvocationError, OpenCodeResumableExitError
from ralph.config.enums import AgentTransport, JsonParserType
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.mcp.artifacts.canonical_submit import submit_artifact_canonical
from ralph.mcp.artifacts.file_backend import (
    DEFAULT_FILE_BACKEND,
    FileBackend,
    PathFileBackend,
)
from ralph.mcp.artifacts.handoffs import handoff_path_for_artifact
from ralph.mcp.tools.artifact import DEFAULT_ARTIFACT_HANDLER_DEPS
from ralph.mcp.tools.md_artifact import handle_submit_md_artifact
from ralph.phases.artifact_freshness import is_stale_since_invocation
from ralph.phases.required_artifacts import RequiredArtifact
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import AgentFailureEvent
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory
from tests._tool_artifact_2_helper_mocksession import MockSession
from tests._tool_artifact_2_helper_mockworkspace import MockWorkspace
from tests.mcp.test_md_plan_spec import _plan_document

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

_TYPE = "development_result"
_RESULT = f".agent/artifacts/{_TYPE}.md"
_RUN_ID = "run-1"
_SECRET = "secret"
_DOCUMENT = f"---\ntype: {_TYPE}\nstatus: completed\n---\n\n## Summary\n\n- [SUM-1] Done.\n"
_PHASES = {_TYPE: "development", "plan": "planning"}
_LONG_AGO_NS = 1_000_000_000_000_000_000
RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_submission_that_failed_on_the_way_leaves_no_result": (
        "also covers an earlier text, which the rollback writes back into the result file"
    ),
}


@pytest.fixture(autouse=True)
def _broker_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RALPH_BROKER_SECRET", _SECRET)


class _NoRoomForTheHandoff(PathFileBackend):
    def replace(self, source: Path, destination: Path) -> None:
        if destination.parent.name == ".agent":
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        super().replace(source, destination)


def _submit(
    root: Path,
    artifact_type: str = _TYPE,
    run_id: str = _RUN_ID,
    backend: FileBackend = DEFAULT_FILE_BACKEND,
    text_at_the_end: str = "",
) -> None:
    submit_artifact_canonical(
        root,
        artifact_type,
        {},
        markdown=(_DOCUMENT if artifact_type == _TYPE else _plan_document()) + text_at_the_end,
        run_id=run_id,
        deps=replace(DEFAULT_ARTIFACT_HANDLER_DEPS, receipt_secret=_SECRET, backend=backend),
    )


def _edit(root: Path) -> None:
    submitted = (root / _RESULT).stat()
    (root / _RESULT).write_text(_DOCUMENT.replace("Done", "Gone"), encoding="utf-8")
    os.utime(root / _RESULT, ns=(submitted.st_atime_ns, submitted.st_mtime_ns))


def _submit_plan(root: Path) -> None:
    _submit(root, "plan")


def _only_declare(root: Path) -> None:
    del root


def _submit_a_refused_document(root: Path) -> None:
    refused = _DOCUMENT.replace("status: completed", "status: nonsense")
    result = handle_submit_md_artifact(
        MockSession(), MockWorkspace(root), {"artifact_type": _TYPE, "content": refused}
    )
    assert result.is_error


def _damage(root: Path) -> None:
    (root / _RESULT).write_text("no document", encoding="utf-8")


def _run(
    root: Path,
    *attempts: Callable[[Path], None],
    exit_code: int = 0,
    artifact_type: str = _TYPE,
) -> tuple[bool, int]:
    phase = _PHASES[artifact_type]
    started: list[int] = []

    def invoke(
        config: AgentConfig, prompt_file: str, *, options: object | None = None
    ) -> Iterable[object]:
        del config, prompt_file, options
        started.append(1)
        attempts[len(started) - 1](root)
        yield "{}"
        if len(started) < len(attempts):
            raise OpenCodeResumableExitError("codex", "session-1")
        if exit_code:
            raise AgentInvocationError("codex", exit_code, "the agent broke off")

    display_context = make_display_context()
    _RegistryFactory._agent_config = AgentConfig(
        cmd="codex", json_parser=JsonParserType.CODEX, transport=AgentTransport.CODEX
    )
    (root / "PROMPT.md").write_text(
        f'Submit with ralph_submit_md_artifact(artifact_type="{artifact_type}")', encoding="utf-8"
    )
    event = execute_agent_effect(
        InvokeAgentEffect(
            agent_name="codex/model", phase=phase, prompt_file=str(root / "PROMPT.md")
        ),
        UnifiedConfig(general=GeneralConfig(max_same_agent_retries=len(attempts) - 1)),
        make_test_pipeline_deps(
            display_context,
            bridge=_FakeMcpBridge(),
            registry_factory=_RegistryFactory.from_config,
        ),
        WorkspaceScope(root),
        display_context=display_context,
        run_id=_RUN_ID,
        invoke_agent=invoke,
        agent_invocation_error=AgentInvocationError,
        attempt_finalizer=None,
        required_artifact=RequiredArtifact(
            phase=phase,
            artifact_type=artifact_type,
            artifact_path=f".agent/artifacts/{artifact_type}.md",
            markdown_path=None,
            normalizer=None,
        ),
    )
    return not isinstance(event, AgentFailureEvent), len(started)


def _is_stale(root: Path) -> bool:
    return is_stale_since_invocation(FsWorkspace(root), "development", _RESULT)


@pytest.mark.parametrize("exit_code", [0, 1])
def test_the_same_document_submitted_again_is_a_result(tmp_path: Path, exit_code: int) -> None:
    _submit(tmp_path)

    assert _run(tmp_path, _submit, exit_code=exit_code) == (True, 1)

    assert _is_stale(tmp_path) is False


@pytest.mark.parametrize("exit_code", [0, 1])
def test_a_document_from_an_earlier_attempt_is_no_result(tmp_path: Path, exit_code: int) -> None:
    _submit(tmp_path)

    assert _run(tmp_path, lambda _root: None, exit_code=exit_code)[0] is False

    assert _is_stale(tmp_path) is True


def test_a_plan_that_a_new_planner_confirms_unchanged_is_a_result(tmp_path: Path) -> None:
    _submit_plan(tmp_path)

    assert _run(tmp_path, _submit_plan, artifact_type="plan") == (True, 1)


@pytest.mark.parametrize("after_the_resume", [_submit, _only_declare])
def test_a_resumed_agent_keeps_the_result_it_submitted_before(
    tmp_path: Path, after_the_resume: Callable[[Path], None]
) -> None:
    assert _run(tmp_path, _submit, after_the_resume) == (True, 2)


@pytest.mark.parametrize("earlier_run", [_RUN_ID, "run-0"])
@pytest.mark.parametrize("artifact_type", [_TYPE, "plan"])
def test_a_resumed_agent_that_never_submitted_has_no_result(
    tmp_path: Path, artifact_type: str, earlier_run: str
) -> None:
    _submit(tmp_path, artifact_type, earlier_run)

    counts, _started = _run(tmp_path, _only_declare, _only_declare, artifact_type=artifact_type)

    assert counts is False


@pytest.mark.parametrize("earlier_text", ["", "\nAn earlier text.\n"])
@pytest.mark.parametrize("artifact_type", [_TYPE, "plan"])
def test_a_submission_that_failed_on_the_way_leaves_no_result(
    tmp_path: Path, artifact_type: str, earlier_text: str
) -> None:
    _submit(tmp_path, artifact_type, text_at_the_end=earlier_text)
    os.utime(tmp_path / f".agent/artifacts/{artifact_type}.md", ns=(_LONG_AGO_NS, _LONG_AGO_NS))

    def fail(root: Path) -> None:
        (root / handoff_path_for_artifact(artifact_type)).unlink()
        with pytest.raises(OSError, match="No space left"):
            _submit(root, artifact_type, backend=_NoRoomForTheHandoff())

    assert _run(tmp_path, fail, artifact_type=artifact_type)[0] is False


def test_the_same_text_written_directly_is_a_result(tmp_path: Path) -> None:
    _submit(tmp_path)
    os.utime(tmp_path / _RESULT, ns=(_LONG_AGO_NS, _LONG_AGO_NS))

    def write_it_again(root: Path) -> None:
        (root / _RESULT).write_text(_DOCUMENT, encoding="utf-8")

    assert _run(tmp_path, write_it_again)[0] is True

    assert _is_stale(tmp_path) is False


def test_a_refused_submission_leaves_no_result(tmp_path: Path) -> None:
    _submit(tmp_path)

    assert _run(tmp_path, _submit_a_refused_document, _only_declare)[0] is False


@pytest.mark.parametrize("change", [_edit, _damage])
def test_a_result_changed_before_the_agent_is_resumed_does_not_count(
    tmp_path: Path, change: Callable[[Path], None]
) -> None:
    def submit_and_change(root: Path) -> None:
        _submit(root)
        change(root)

    assert _run(tmp_path, submit_and_change, _only_declare)[0] is False


def test_a_result_damaged_by_the_resumed_agent_is_checked_again(tmp_path: Path) -> None:
    assert _run(tmp_path, _submit, _damage)[0] is False


def test_a_submission_does_not_vouch_for_a_file_changed_afterwards(tmp_path: Path) -> None:
    _submit(tmp_path)

    def submit_and_edit(root: Path) -> None:
        _submit(root)
        _edit(root)

    assert _run(tmp_path, submit_and_edit)[0] is False


def test_an_accepted_document_replaced_before_the_phase_reads_it_is_stale(tmp_path: Path) -> None:
    _submit(tmp_path)
    assert _run(tmp_path, _submit)[0] is True

    _edit(tmp_path)

    assert _is_stale(tmp_path) is True
