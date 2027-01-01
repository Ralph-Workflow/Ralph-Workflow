from __future__ import annotations

import json
import shutil
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.executor.process import ProcessResult, ProcessRunOptions
from ralph.language_detector.models import ProjectStack
from ralph.mcp.server import WireLedgerIOError
from ralph.mcp.tools.workspace import handle_media_capture
from ralph.pipeline import runner
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.state import PipelineState
from ralph.project_policy import markers, remediation
from ralph.project_policy.capture_failure_record import (
    capture_block_notice,
    check_recorded_capture_failure,
)
from ralph.project_policy.capture_probe import probe_rejected_capture
from ralph.project_policy.cli_integration import LoadResult, run_project_policy_readiness
from ralph.project_policy.models import PolicyFinding, ReadinessResult, ReadinessStatus
from ralph.project_policy.open_points import OpenPoint, OpenPoints
from ralph.project_policy.pipeline_graph import PHASE_REMEDIATION
from ralph.visual.before_set import finish_development
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH
from ralph.workspace import WorkspaceScope
from tests._capture_project import project_whose_capture_writes_a_folder

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from ralph.mcp.tools.workspace import MediaCaptureResult
    from ralph.workspace import FsWorkspace

    Renderer = Callable[..., ProcessResult]

_FAILS = "fails"
_SLOW = "1440x900 light error"
_FIRST = "375x812 light default"
_COMMAND = "sh capture.sh"


def _renderer(
    command: str, args: Sequence[str] = (), *, options: ProcessRunOptions | None = None
) -> ProcessResult:
    assert options is not None and options.cwd is not None and options.env is not None
    assert options.timeout == 30
    root, env = Path(options.cwd), options.env
    name = (
        f"{env['RALPH_CAPTURE_VIEWPORT_WIDTH']}x{env['RALPH_CAPTURE_VIEWPORT_HEIGHT']} "
        f"{env['RALPH_CAPTURE_THEME']} {env['RALPH_CAPTURE_STATE']}"
    )
    with (root / "asked").open("a") as asked:
        asked.write(f"{name}\n")
    failing = (root / _FAILS).read_text().splitlines()
    if name in failing or "all" in failing:
        return ProcessResult((command, *args), 1, "", f"{name} was not ready after 12 s\n")
    shutil.copyfile(root / "page.png", env["RALPH_CAPTURE_OUTPUT"])
    return ProcessResult((command, *args), 0, "", "")


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FsWorkspace:
    monkeypatch.setenv("RALPH_BROKER_SECRET", "secret")
    monkeypatch.setattr(
        "ralph.mcp.tools.workspace._media_capture.handle_media_capture",
        partial(handle_media_capture, executor=_renderer),
    )
    monkeypatch.setattr(
        runner,
        "execute_effect_with_optional_display",
        lambda *_args, **_kwargs: runner.PipelineEvent.AGENT_SUCCESS,
    )
    return project_whose_capture_writes_a_folder(tmp_path)


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(lambda message: seen.append(str(message)), level="WARNING")
    yield seen
    logger.remove(sink)


def _develop(workspace: FsWorkspace, *failing: str) -> None:
    workspace.write(_FAILS, "\n".join(failing))
    workspace.write("prompt.md", "Do the work.\n")
    finish_development(workspace.root)
    runner.invoke_execute_effect_with_optional_display(
        InvokeAgentEffect(agent_name="dev", phase="development", prompt_file="prompt.md"),
        None,
        WorkspaceScope(workspace.root),
        display=None,
        verbosity=None,
        state=None,
        policy_bundle=None,
        pre_phase_role="execution",
        pre_phase_drain="development",
        run_id="run",
    )


def _asked(workspace: FsWorkspace) -> list[str]:
    return workspace.read("asked").splitlines() if workspace.exists("asked") else []


def test_a_slow_page_after_other_pictures_of_the_same_pass_is_no_finding(
    workspace: FsWorkspace,
) -> None:
    _develop(workspace, _SLOW)

    assert _asked(workspace)[-1] == _SLOW
    assert check_recorded_capture_failure(workspace) == []


def test_a_slow_first_page_is_no_finding_once_a_picture_exists(workspace: FsWorkspace) -> None:
    _develop(workspace)
    _develop(workspace, _FIRST)

    assert check_recorded_capture_failure(workspace) == []
    assert _FIRST in capture_block_notice(workspace)


def test_a_command_that_never_took_a_picture_is_a_finding(workspace: FsWorkspace) -> None:
    _develop(workspace, "all")

    (finding,) = check_recorded_capture_failure(workspace)
    assert _COMMAND in finding.missing_evidence


def test_the_proof_lapses_with_the_declared_command(workspace: FsWorkspace) -> None:
    _develop(workspace, _SLOW)
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy.replace(_COMMAND, "sh other.sh"))
    assert capture_block_notice(workspace) == ""

    _develop(workspace, "all")

    (finding,) = check_recorded_capture_failure(workspace)
    assert "sh other.sh" in finding.missing_evidence


def test_the_proof_outlives_other_changes_of_the_policy(workspace: FsWorkspace) -> None:
    _develop(workspace, _SLOW)
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, f"{policy}\nMore words.\n")

    assert _SLOW in capture_block_notice(workspace)


def test_every_prompt_names_the_picture_until_it_succeeds(
    workspace: FsWorkspace, warnings: list[str]
) -> None:
    for _round in range(3):
        _develop(workspace, _SLOW)
        notice = capture_block_notice(workspace)
        assert f"1 picture failed: {_SLOW}: " in notice
        assert f"{_SLOW} was not ready after 12 s" in notice
        assert f"`{_COMMAND}`" in notice

    assert len([line for line in warnings if "visual-review incomplete" in line]) == 1

    _develop(workspace)

    assert capture_block_notice(workspace) == ""


def test_a_picture_that_was_not_tried_again_is_still_named(workspace: FsWorkspace) -> None:
    _develop(workspace, _SLOW)
    _develop(workspace, _FIRST)

    notice = capture_block_notice(workspace)
    assert "2 pictures failed" in notice
    assert _SLOW in notice and _FIRST in notice


def test_a_picture_the_policy_no_longer_declares_is_forgotten(workspace: FsWorkspace) -> None:
    _develop(workspace, _SLOW)
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy.replace("1440x900", "1280x800"))
    _develop(workspace)

    assert capture_block_notice(workspace) == ""


def _remediate(workspace: FsWorkspace, repair: Callable[[], None]) -> list[PolicyFinding]:
    def agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del phase, prompt_path, progress_check
        repair()
        return True

    before = check_recorded_capture_failure(workspace)
    assert len(before) == 1
    after = remediation.run_remediation_phase(
        workspace,
        ProjectStack(primary_language="Python"),
        before,
        invoke_agent=agent,
        probe_capture=probe_rejected_capture,
    )
    return [finding for finding in after if finding.requirement_id == before[0].requirement_id]


def test_a_round_that_repairs_the_command_clears_the_finding(workspace: FsWorkspace) -> None:
    _develop(workspace, "all")
    workspace.remove("asked")

    assert _remediate(workspace, lambda: workspace.write(_FAILS, "")) == []

    assert _asked(workspace) == [_FIRST]


def test_a_round_that_repairs_nothing_keeps_the_finding(workspace: FsWorkspace) -> None:
    _develop(workspace, "all")

    (finding,) = _remediate(workspace, lambda: None)

    assert "was not ready after 12 s" in finding.missing_evidence


def _start(
    workspace: FsWorkspace, on_agents_start: Callable[[], None] = lambda: None
) -> tuple[list[str], list[str]]:
    said: list[str] = []
    rounds: list[str] = []

    def agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del prompt_path, progress_check
        rounds.append(phase)
        return True

    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, f"{markers.POLICY_SCHEMA_MARKER}\n{policy}")
    scope = WorkspaceScope(workspace.root)
    run_project_policy_readiness(
        load_result=LoadResult(
            config=UnifiedConfig(),
            workspace_scope=scope,
            initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="run",
        ),
        display_context=make_display_context(),
        workspace_factory=lambda: workspace,
        emit_factory=said.append,
        invoke_remediation_agent_factory=lambda _workspace: agent,
        working_tree_snapshot=lambda _scope: frozenset(),
        land_policy_round=lambda *_args: (),
        on_agents_start=on_agents_start,
    )
    return said, rounds


@pytest.fixture
def _only_capture_findings(monkeypatch: pytest.MonkeyPatch) -> None:
    from ralph.project_policy import cli_integration

    def check(checked: FsWorkspace, *_args: object, **_kwargs: object) -> ReadinessResult:
        findings = check_recorded_capture_failure(checked)
        status = ReadinessStatus.REMEDIATION_REQUIRED if findings else ReadinessStatus.READY
        return ReadinessResult(status=status, findings=findings)

    monkeypatch.setattr(cli_integration, "run_policy_readiness_preflight", check)


def _old_record(workspace: FsWorkspace, reason: str) -> None:
    record = {"command": _COMMAND, "policy_sha256": "0" * 64, "reason": reason, "reason_sha256": ""}
    workspace.write(markers.CAPTURE_FAILURE_REL_PATH, json.dumps(record))


def test_an_old_record_costs_no_round_when_the_command_works(workspace: FsWorkspace) -> None:
    workspace.write(_FAILS, _SLOW)
    _old_record(workspace, "renderer exited with returncode=1: the page was not ready")
    workspace.write(".agent/tmp/draft.md", "keep me")
    before = set(workspace.root.rglob("*"))

    tried = probe_rejected_capture(workspace)

    assert "took a picture" in tried
    assert _asked(workspace) == [_FIRST]
    assert check_recorded_capture_failure(workspace) == []
    assert "the page was not ready" in capture_block_notice(workspace)
    left = {path.name for path in set(workspace.root.rglob("*")) - before}
    assert left == {"visual_capture_pictures.json", "asked"}
    assert workspace.read(".agent/tmp/draft.md") == "keep me"
    assert probe_rejected_capture(workspace) == ""

    _develop(workspace)

    assert capture_block_notice(workspace) == ""


@pytest.mark.usefixtures("_only_capture_findings")
def test_the_start_tries_the_command_once_before_it_starts_a_round(
    workspace: FsWorkspace,
) -> None:
    workspace.write(_FAILS, "")
    _old_record(workspace, "the page was not ready")

    said, rounds = _start(workspace)

    assert rounds == []
    assert any("took a picture" in line for line in said)
    (announced,) = [at for at, line in enumerate(said) if "trying the capture command" in line]
    assert "took a picture" in said[announced + 1]
    assert not any("the declared capture command" in line for line in said)
    assert _asked(workspace) == [_FIRST]


def test_the_trial_picture_is_announced_before_the_command_runs(workspace: FsWorkspace) -> None:
    workspace.write(_FAILS, "")
    _old_record(workspace, "the page was not ready")
    said: list[tuple[str, bool]] = []

    for _start_of_a_run in range(2):
        probe_rejected_capture(
            workspace, lambda line: said.append((line, workspace.exists("asked")))
        )

    ((line, already_asked),) = said
    assert "trying the capture command with one picture" in line
    assert not already_asked


@pytest.mark.usefixtures("_only_capture_findings")
def test_the_start_names_the_failure_when_the_command_still_fails(workspace: FsWorkspace) -> None:
    workspace.write(_FAILS, "all")
    _old_record(workspace, "the page was not ready")

    said, rounds = _start(workspace)

    assert _asked(workspace) == [_FIRST] * (1 + rounds.count(PHASE_REMEDIATION))
    assert PHASE_REMEDIATION in rounds
    assert any("failed when tried with one picture" in line for line in said)


@pytest.mark.usefixtures("_only_capture_findings")
@pytest.mark.parametrize(("failing", "told"), [("", 0), ("all", 1)])
def test_the_start_tells_when_agents_begin_to_work(
    workspace: FsWorkspace, failing: str, told: int
) -> None:
    workspace.write(_FAILS, failing)
    _old_record(workspace, "the page was not ready")
    calls: list[None] = []

    _said, rounds = _start(workspace, lambda: calls.append(None))

    assert len(calls) == told
    assert bool(rounds) is bool(told)


def test_a_tool_that_is_missing_leaves_the_record_and_says_so(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(command: str, args: Sequence[str] = (), *, options: object = None) -> ProcessResult:
        del args, options
        raise FileNotFoundError(command)

    monkeypatch.setattr(
        "ralph.mcp.tools.workspace._media_capture.handle_media_capture",
        partial(handle_media_capture, executor=missing),
    )
    _old_record(workspace, "the page was not ready")

    tried = probe_rejected_capture(workspace)

    assert "could not be tried" in tried and "the recorded failure stands" in tried
    assert len(check_recorded_capture_failure(workspace)) == 1


def test_a_changed_word_in_the_policy_does_not_close_the_finding(workspace: FsWorkspace) -> None:
    _develop(workspace, "all")
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, f"{policy}.")

    assert len(check_recorded_capture_failure(workspace)) == 1


def test_a_changed_command_is_judged_by_a_picture_of_its_own(workspace: FsWorkspace) -> None:
    _develop(workspace, "all")
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)

    def declare_another() -> None:
        workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy.replace(_COMMAND, "sh other.sh"))

    (finding,) = _remediate(workspace, declare_another)

    assert "sh other.sh" in finding.missing_evidence


@pytest.mark.parametrize(
    ("points", "counted"),
    [(1, "1 open point from the last review is"), (2, "2 open points from the last review are")],
)
def test_the_start_says_what_remediation_begins_for(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch, points: int, counted: str
) -> None:
    from ralph.project_policy import cli_integration

    finding = PolicyFinding("RWP-X", "a.md", "the capture command failed", "repair it")
    monkeypatch.setattr(
        cli_integration,
        "run_policy_readiness_preflight",
        lambda *_args, **_kwargs: ReadinessResult(
            status=ReadinessStatus.REMEDIATION_REQUIRED, findings=[finding]
        ),
    )
    monkeypatch.setattr(
        "ralph.project_policy.open_points.load",
        lambda _workspace: OpenPoints(tuple(OpenPoint(n, "x", False, ()) for n in range(points))),
    )

    said, _rounds = _start(workspace)

    (line,) = (line for line in said if "policy remediation starts" in line)
    assert "1 blocking finding (the capture command failed)" in line
    assert f"{counted} also on file" in line


@pytest.mark.usefixtures("_only_capture_findings")
@pytest.mark.parametrize("limit_in", ["the script", "the declared command"])
def test_a_limit_raised_and_refused_brings_no_new_round_for_the_same_slow_page(
    workspace: FsWorkspace, limit_in: str
) -> None:
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    script = workspace.read("capture.sh")

    def wait_for(seconds: int) -> None:
        if limit_in == "the script":
            workspace.write("capture.sh", f"WAIT={seconds}\n{script}")
            return
        declared = policy.replace(_COMMAND, f"{_COMMAND} --wait {seconds}")
        workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, declared)

    wait_for(12)
    _develop(workspace, _SLOW)
    wait_for(24)
    _develop(workspace)
    wait_for(12)
    _develop(workspace, _SLOW)

    _said, rounds = _start(workspace)

    assert rounds == []
    assert _SLOW in capture_block_notice(workspace)


def test_the_remediation_agent_is_told_that_a_longer_limit_is_no_repair(
    workspace: FsWorkspace,
) -> None:
    _develop(workspace, "all")

    (finding,) = check_recorded_capture_failure(workspace)

    assert "Raising a time limit" in finding.required_outcome
    assert "is no repair" in finding.required_outcome


def _declare(workspace: FsWorkspace, old: str, new: str) -> None:
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    assert old in policy
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy.replace(old, new))


def _render_with(monkeypatch: pytest.MonkeyPatch, renderer: Renderer) -> None:
    monkeypatch.setattr(
        "ralph.mcp.tools.workspace._media_capture.handle_media_capture",
        partial(handle_media_capture, executor=renderer),
    )


def _writes_nothing(command: str, args: Sequence[str] = (), *, options: object) -> ProcessResult:
    del options
    return ProcessResult((command, *args), 0, "", "")


def _is_missing(command: str, args: Sequence[str] = (), *, options: object) -> ProcessResult:
    del args, options
    raise FileNotFoundError(command)


def _hangs(command: str, args: Sequence[str] = (), *, options: object) -> ProcessResult:
    del args, options
    raise TimeoutError(f"{command} timed out after 30 s")


@pytest.mark.parametrize(
    ("renderer", "reason"),
    [
        (_writes_nothing, "did not write"),
        (_is_missing, "renderer invocation raised"),
        (_hangs, "timed out after 30 s"),
    ],
)
def test_a_new_command_without_a_picture_keeps_the_finding(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch, renderer: Renderer, reason: str
) -> None:
    _develop(workspace, "all")
    _render_with(monkeypatch, renderer)

    (finding,) = _remediate(workspace, lambda: _declare(workspace, _COMMAND, "sh other.sh"))

    assert "sh other.sh" in finding.missing_evidence
    assert reason in finding.missing_evidence


def test_a_command_that_ends_without_a_picture_was_tried(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _develop(workspace, "all")
    _render_with(monkeypatch, _writes_nothing)

    tried = probe_rejected_capture(workspace)

    assert "failed when tried with one picture" in tried
    (finding,) = check_recorded_capture_failure(workspace)
    assert "did not write" in finding.missing_evidence


def test_a_wrong_target_is_a_finding_although_the_command_took_pictures(
    workspace: FsWorkspace,
) -> None:
    _develop(workspace)
    _declare(workspace, "design_target: /shop", "design_target: /shopx")
    _develop(workspace, "all")

    (finding,) = check_recorded_capture_failure(workspace)
    assert "`/shopx`" in finding.missing_evidence
    assert "design_target" in finding.required_outcome


@pytest.mark.parametrize(
    ("renderer", "reason"), [(_is_missing, "renderer invocation raised"), (_hangs, "timed out")]
)
def test_the_finding_names_the_new_target_when_its_trial_cannot_finish(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch, renderer: Renderer, reason: str
) -> None:
    _develop(workspace, "all")
    _declare(workspace, "design_target: /shop", "design_target: /cart")
    _render_with(monkeypatch, renderer)

    probe_rejected_capture(workspace)

    (finding,) = check_recorded_capture_failure(workspace)
    assert "`/cart`" in finding.missing_evidence
    assert reason in finding.missing_evidence


def test_a_slow_page_of_another_target_is_no_longer_named(workspace: FsWorkspace) -> None:
    _develop(workspace, _SLOW)
    _declare(workspace, "design_target: /shop", "design_target: /cart")

    assert capture_block_notice(workspace) == ""


def test_a_correct_new_target_costs_no_round(workspace: FsWorkspace) -> None:
    _develop(workspace, "all")
    _declare(workspace, "design_target: /shop", "design_target: /cart")
    workspace.write(_FAILS, "")

    assert "took a picture" in probe_rejected_capture(workspace)
    assert check_recorded_capture_failure(workspace) == []
    assert capture_block_notice(workspace) == ""


@pytest.mark.usefixtures("_only_capture_findings")
def test_a_full_ledger_does_not_stop_the_start(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_space(*_args: object, **_kwargs: object) -> None:
        raise WireLedgerIOError("no space left")

    monkeypatch.setattr("ralph.mcp.tools.workspace._media_capture.append_wire_record", no_space)
    workspace.write(_FAILS, "")
    _old_record(workspace, "the page was not ready")

    said, _rounds = _start(workspace)

    assert any("took a picture" in line for line in said)


def test_a_picture_replaced_by_another_capture_is_no_failed_picture(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch, warnings: list[str]
) -> None:
    capture: Callable[..., MediaCaptureResult] = partial(handle_media_capture, executor=_renderer)

    def replaced(root: Path, **options: object) -> MediaCaptureResult:
        result = capture(root, **options)
        (root / result.cells[0].output_path).write_bytes(b"from another capture")
        return result

    monkeypatch.setattr("ralph.mcp.tools.workspace._media_capture.handle_media_capture", replaced)

    _develop(workspace)

    assert capture_block_notice(workspace) == ""
    assert any("another capture replaced" in line for line in warnings)
