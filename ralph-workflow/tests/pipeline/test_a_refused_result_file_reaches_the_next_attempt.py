from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from ralph.agents.completion_signals import evaluate_completion
from ralph.agents.invoke import AgentInvocationError
from ralph.config.enums import AgentTransport, JsonParserType
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.phases.required_artifacts import RequiredArtifact, retry_hint_path
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import AgentFailureEvent
from ralph.pipeline.refused_fallback import keep_refused_fallback
from ralph.project_policy import open_points
from ralph.project_policy.analysis import read_analysis_decision
from ralph.project_policy.analysis_decision import AnalysisDecision
from ralph.project_policy.markers import CANONICAL_DIR
from ralph.project_policy.pipeline_graph import PHASE_ANALYSIS
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

_TYPE = "policy_remediation_analysis_decision"
_RESULT = f".agent/artifacts/{_TYPE}.md"
_FILE = f".agent/tmp/{_TYPE}.md"
_DRAFT = f".agent/artifacts/.{_TYPE}.draft.md"
_GUARDS = ("sh tools/a.sh", "make lint")
_RUN_ID = "run-1"


def _approval(*guards: str, earlier: tuple[str, ...] = ()) -> str:
    items = "".join(
        f"- [PR-{index}] Criterion: guard rail `{guard}`. Expected observation: its seed fails. "
        "Verdict: met. Evidence: seed exited 1. Location: policy.md:3.\n"
        for index, guard in enumerate(guards, 1)
    )
    points = "\n## Earlier Points\n\n" + "\n".join(earlier) + "\n" if earlier else ""
    return (
        f"---\ntype: {_TYPE}\nstatus: completed\n---\n\n## Summary\n\n- [SUM-1] Judged.\n"
        f"{points}\n## Criterion Verdicts\n\n{items}"
    )


def _artifact(path: str = _RESULT) -> RequiredArtifact:
    return RequiredArtifact(
        phase=PHASE_ANALYSIS,
        artifact_type=_TYPE,
        artifact_path=path,
        markdown_path=None,
        normalizer=None,
    )


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _is_taken(root: Path) -> bool:
    signals = evaluate_completion(root, required_artifact=_artifact(), run_id=_RUN_ID)
    return signals.artifact_types == (_TYPE,) and not signals.unsubmitted_draft_present


def _declare_guards(root: Path, *names: str) -> None:
    rows = "".join(
        f"| {name} | Owner | outcome | condition | scope | deterministic: {guard} | never |\n"
        for name, guard in zip(names, _GUARDS, strict=True)
    )
    _write(
        root / CANONICAL_DIR / "linting-policy.md",
        "## Guard inventory\n\n"
        "| Guard | Owner | Protected outcome | Detected condition | Claim scope | Enforcement "
        f"| Retirement trigger |\n|---|---|---|---|---|---|---|\n{rows}",
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    _declare_guards(tmp_path, "Script", "Lint")
    return tmp_path


def _attempt(root: Path, content: str, *, broken_off: bool) -> object:
    def invoke(
        config: AgentConfig, prompt_file: str, *, options: object | None = None
    ) -> Iterable[object]:
        del config, prompt_file, options
        _write(root / _FILE, content)
        yield "{}"
        if broken_off:
            raise AgentInvocationError("pi", 1, "required artifact receipt missing")

    display_context = make_display_context()
    _RegistryFactory._agent_config = AgentConfig(
        cmd="pi", json_parser=JsonParserType.PI, transport=AgentTransport.PI
    )
    _write(root / "PROMPT.md", f'Submit with ralph_submit_md_artifact(artifact_type="{_TYPE}")')
    return execute_agent_effect(
        InvokeAgentEffect(
            agent_name="pi/model", phase=PHASE_ANALYSIS, prompt_file=str(root / "PROMPT.md")
        ),
        UnifiedConfig(general=GeneralConfig(max_same_agent_retries=0)),
        make_test_pipeline_deps(
            display_context,
            bridge=_FakeMcpBridge(),
            registry_factory=_RegistryFactory.from_config,
        ),
        WorkspaceScope(root),
        display_context=display_context,
        invoke_agent=invoke,
        agent_invocation_error=AgentInvocationError,
        attempt_finalizer=None,
        required_artifact=_artifact(),
    )


def test_an_approval_left_as_a_file_needs_a_verdict_for_every_guard(project: Path) -> None:
    _write(project / _FILE, _approval(_GUARDS[0]))

    assert _is_taken(project) is False
    assert read_analysis_decision(FsWorkspace(project)).artifact_missing is True


@pytest.mark.parametrize("judged", _GUARDS)
def test_two_guards_with_the_same_name_each_need_a_verdict(project: Path, judged: str) -> None:
    _declare_guards(project, "Guard", "Guard")
    _write(project / _FILE, _approval(judged))

    assert _is_taken(project) is False


def test_an_approval_left_as_a_file_that_covers_every_guard_is_taken(project: Path) -> None:
    _write(project / _FILE, _approval(*_GUARDS))

    assert _is_taken(project) is True
    assert read_analysis_decision(FsWorkspace(project)).status == "completed"


_CAUGHT = "- [OP-1] State: caught. Evidence: the seed exits 1, without it 0"
_SECOND_CAUGHT = "- [OP-2] State: caught. Evidence: the seed exits 1, without it 0"


def _leave_two_points_open(root: Path) -> None:
    open_points.record_review(
        FsWorkspace(root),
        AnalysisDecision(
            status="request_changes",
            what_came_up_short=["Criterion: first seed.", "Criterion: second seed."],
        ),
        tree="",
        decision_text="earlier review",
    )


@pytest.mark.parametrize(
    ("earlier", "rule"),
    [
        ((), "ANALYSIS022"),
        ((_CAUGHT,), "ANALYSIS022"),
        ((_CAUGHT, _CAUGHT, _SECOND_CAUGHT), "REF002"),
        ((_CAUGHT, "- [OP-2] The second seed is caught now."), "ANALYSIS022"),
        ((_CAUGHT, "- [OP-2] State: open. Evidence: State: caught"), "ANALYSIS022"),
        ((_CAUGHT, _SECOND_CAUGHT, "- [OP-9] State: caught. Evidence: exit 1"), "ANALYSIS022"),
    ],
)
def test_a_file_cannot_get_round_the_open_points(
    project: Path, earlier: tuple[str, ...], rule: str
) -> None:
    _leave_two_points_open(project)

    _attempt(project, _approval(*_GUARDS, earlier=earlier), broken_off=False)

    assert _is_taken(project) is False
    assert read_analysis_decision(FsWorkspace(project)).artifact_missing is True
    assert rule in (project / retry_hint_path(PHASE_ANALYSIS)).read_text(encoding="utf-8")


def test_a_file_that_settles_every_open_point_is_taken(project: Path) -> None:
    _leave_two_points_open(project)
    _write(project / _FILE, _approval(*_GUARDS, earlier=(_CAUGHT, _SECOND_CAUGHT)))

    assert _is_taken(project) is True


@pytest.mark.parametrize("broken_off", [False, True])
def test_the_next_attempt_learns_what_the_refused_file_lacked(
    project: Path, broken_off: bool
) -> None:
    refused = _approval(_GUARDS[0])

    event = _attempt(project, refused, broken_off=broken_off)

    assert isinstance(event, AgentFailureEvent)
    assert read_analysis_decision(FsWorkspace(project)).artifact_missing is True
    hint = (project / retry_hint_path(PHASE_ANALYSIS)).read_text(encoding="utf-8")
    assert "ANALYSIS021" in hint
    assert f"`{_GUARDS[1]}`" in hint
    assert f"`{_GUARDS[0]}`" not in hint
    assert (project / _DRAFT).read_text(encoding="utf-8") == refused
    assert not (project / _FILE).exists()


def test_a_corrected_file_settles_the_draft_of_the_refused_one(project: Path) -> None:
    _attempt(project, _approval(_GUARDS[0]), broken_off=False)
    _write(project / _FILE, _approval(*_GUARDS))
    later = (project / _DRAFT).stat().st_mtime_ns + 10**9
    os.utime(project / _FILE, ns=(later, later))

    assert _is_taken(project) is True


def test_a_refused_file_does_not_replace_a_newer_draft(project: Path) -> None:
    _write(project / _DRAFT, "newer")
    _write(project / _FILE, _approval(_GUARDS[0]))
    earlier = (project / _DRAFT).stat().st_mtime_ns - 10**9
    os.utime(project / _FILE, ns=(earlier, earlier))

    assert keep_refused_fallback(project, _artifact(), "last_retry_error_x.txt") is False
    assert (project / _DRAFT).read_text(encoding="utf-8") == "newer"


def test_a_worker_keeps_its_refused_file_in_its_own_folder(project: Path) -> None:
    worker = project / ".agent/workers/unit-1"
    _write(worker / f"tmp/{_TYPE}.md", _approval(_GUARDS[0]))
    artifact = _artifact(f".agent/workers/unit-1/artifacts/{_TYPE}.md")

    assert keep_refused_fallback(project, artifact, "last_retry_error_x.txt") is True
    assert (worker / f"artifacts/.{_TYPE}.draft.md").exists()
    assert "ANALYSIS021" in (worker / "tmp/last_retry_error_x.txt").read_text(encoding="utf-8")
    assert not (project / _DRAFT).exists()
