from __future__ import annotations

import json
import re
import shutil
import struct
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.cli.commands.run import invalidate_pipeline_state_if_prompt_changed
from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.executor.process import ProcessResult, ProcessRunOptions
from ralph.mcp.tools.workspace import handle_media_capture, handle_read_media
from ralph.phases.phase_timing_record import PhaseTimingRecord
from ralph.pipeline import checkpoint, runner
from ralph.pipeline.effects import CommitEffect, InvokeAgentEffect
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.prompt_digest import materialized_prompt_copy_path, record_prompt_digest
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.visual import before_set
from ralph.visual.before_set import (
    before_set_notice,
    begin_development,
    finish_development,
)
from ralph.visual.development_start import (
    DEVELOPMENT_START_PATH,
    DevelopmentStart,
    save_development_start,
)
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH
from ralph.workspace import FsWorkspace, WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests.mock_session_with_manifest import MockSessionWithManifest

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ralph.policy.models import PolicyBundle

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_later_rounds_and_the_analysis_see_the_same_before_pictures": "two development rounds took 10 pictures each after they ended, which nothing read; now only the 10 before pictures are taken",
    "test_a_resume_in_development_with_a_set_and_uncommitted_changes_takes_no_new_set": "the 10 further pictures were the ones after development, which are no longer taken; the resumed run takes none",
}

_PROMPT = ".agent/tmp/development_prompt.md"
_BASELINES = ".agent/tmp/visual-baseline"
_REGISTRY = ".agent/tmp/media_registry.json"
_PNG = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 375, 812) + b"0" * 9
_FACTS = (
    "# Design system\n\n"
    "RALPH-FACT: design_capture_command: sh capture.sh\n"
    "RALPH-FACT: viewports: 375x812, 1440x900\n"
    "RALPH-FACT: themes: light\n"
    "RALPH-FACT: states: default, empty, loading, error, overflow\n"
)
_CAPTURES = 'echo x >> taken\ncat page.png > "$RALPH_CAPTURE_OUTPUT"\n'
_CANNOT_CAPTURE = "echo no display >&2\nexit 3\n"
_URI = re.compile(r"ralph://media/[0-9a-f-]+")


@pytest.fixture
def workspace(tmp_path: Path) -> FsWorkspace:
    workspace = FsWorkspace(tmp_path)
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, _FACTS + "RALPH-FACT: design_target: /shop\n")
    workspace.write("capture.sh", _CAPTURES)
    (tmp_path / "page.png").write_bytes(_PNG + b"old look")
    workspace.write(".agent/PLAN.md", "Restyle the shop")
    return workspace


def _capture_without_a_process(
    command: str, args: Sequence[str] = (), *, options: ProcessRunOptions | None = None
) -> ProcessResult:
    assert options is not None and options.cwd is not None and options.env is not None
    root = Path(options.cwd)
    script = (root / "capture.sh").read_text()
    if (command, args[0]) != ("sh", "capture.sh") or script not in (_CAPTURES, _CANNOT_CAPTURE):
        pytest.fail(f"no stand-in for {command} {args}: {script}")
    if script == _CANNOT_CAPTURE:
        return ProcessResult((command, *args), 3, "", "no display\n")
    with (root / "taken").open("a") as taken:
        taken.write("x\n")
    shutil.copyfile(root / "page.png", root / options.env["RALPH_CAPTURE_OUTPUT"])
    return ProcessResult((command, *args), 0, "", "")


@pytest.fixture
def develop(
    develop_with_real_captures: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> Callable[..., str]:
    monkeypatch.setattr(
        "ralph.mcp.tools.workspace._media_capture.handle_media_capture",
        partial(handle_media_capture, executor=_capture_without_a_process),
    )
    return develop_with_real_captures


@pytest.fixture
def develop_with_real_captures(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., str]:
    monkeypatch.setenv("RALPH_BROKER_SECRET", "secret")
    seen: list[str] = []
    looks = iter(range(100))

    def agent(*_args: object, **_kwargs: object) -> object:
        seen.append(workspace.read(_PROMPT))
        (workspace.root / "page.png").write_bytes(_PNG + b"new look %d" % next(looks))
        return runner.PipelineEvent.AGENT_SUCCESS

    monkeypatch.setattr(runner, "execute_effect_with_optional_display", agent)

    def run(prompt_file: str = _PROMPT, state: PipelineState | None = None) -> str:
        workspace.write(_PROMPT, "Do the work.\n")
        runner.invoke_execute_effect_with_optional_display(
            InvokeAgentEffect(agent_name="dev", phase="development", prompt_file=prompt_file),
            None,
            WorkspaceScope(workspace.root),
            display=None,
            verbosity=None,
            state=state,
            policy_bundle=None,
            pre_phase_role="execution",
            pre_phase_drain="development",
            run_id="a-new-id-every-time",
        )
        return seen[-1]

    return run


def _taken(workspace: FsWorkspace) -> int:
    path = workspace.root / "taken"
    return len(path.read_text().splitlines()) if path.exists() else 0


def _copy(workspace: FsWorkspace, uri: str) -> Path:
    return workspace.root / ".agent/tmp/media" / uri.rpartition("/")[2]


def test_the_developer_gets_the_before_pictures_of_the_declared_page(
    workspace: FsWorkspace, develop_with_real_captures: Callable[..., str]
) -> None:
    head = "0123456789abcdef" * 2 + "01234567"
    workspace.write(".git/HEAD", f"{head}\n")

    prompt = develop_with_real_captures()

    handles = _URI.findall(prompt)
    assert prompt.startswith("Do the work.")
    assert len(set(handles)) == 10
    assert all(_copy(workspace, uri).read_bytes().endswith(b"old look") for uri in handles)
    assert "`/shop`" in prompt
    assert head[:12] in prompt
    assert re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d UTC", prompt)
    assert "no before picture of any other page" in prompt
    assert "1440x900, light, overflow" in prompt


def test_later_rounds_and_the_analysis_see_the_same_before_pictures(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    first = _URI.findall(develop())
    second = _URI.findall(develop())

    assert second == first
    assert _taken(workspace) == 10

    policy = cached_default_policy_bundle()
    workspace.write("PROMPT.md", "Restyle the shop")
    workspace.write(".agent/artifacts/plan.md", workspace.read(".agent/PLAN.md"))
    analysis = workspace.read(
        materialize_prompt_for_phase(
            PromptPhaseContext(
                phase="development_analysis",
                workspace=workspace,
                pipeline_policy=policy.pipeline,
                session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.ANALYSIS),
                workspace_root=workspace.root,
            ),
            PromptPhaseOptions(artifacts_policy=policy.artifacts),
        )
    )
    assert _URI.findall(analysis) == first


def test_the_next_cycle_gets_its_own_before_pictures(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    first = _URI.findall(develop())
    finish_development(workspace.root)
    workspace.write(".agent/PLAN.md", "Restyle the basket")

    second = _URI.findall(develop())

    assert second and not set(first) & set(second)
    assert _copy(workspace, second[0]).read_bytes().endswith(b"new look 0")
    assert len(list((workspace.root / _BASELINES).glob("*.json"))) == 1


def _assert_no_before(workspace: FsWorkspace, prompt: str, why: str) -> None:
    assert _URI.findall(prompt) == []
    assert "Ralph has no before pictures" in prompt
    assert why in prompt
    assert "no reason to report `blocked`" in prompt
    rows = json.loads(workspace.read(_REGISTRY))["artifacts"] if workspace.exists(_REGISTRY) else []
    for row in rows:
        if row.get("kept_for"):
            assert _copy(workspace, row["uri"]).read_bytes().endswith(b"old look")


def test_a_capture_that_failed_before_development_is_not_made_up_for_later(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    working = workspace.read("capture.sh")
    workspace.write("capture.sh", _CANNOT_CAPTURE)
    _assert_no_before(workspace, develop(), "before the first development run")
    workspace.write("capture.sh", working)

    prompt = develop()

    _assert_no_before(workspace, prompt, "before the first development run")
    assert "It takes none later" in prompt


@pytest.mark.parametrize(
    ("old", "new"),
    [("design_target: /shop", "design_target: /basket"), ("375x812", "390x844")],
)
def test_another_page_or_viewport_gets_no_later_before_pictures(
    workspace: FsWorkspace, develop: Callable[..., str], old: str, new: str
) -> None:
    handles = _URI.findall(develop())
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy.replace(old, new))

    _assert_no_before(workspace, develop(), "changed after development started")

    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy)
    assert _URI.findall(develop()) == handles


def test_a_page_declared_during_development_gets_no_before_pictures(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, _FACTS)
    assert develop() == "Do the work.\n"
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy)

    _assert_no_before(workspace, develop(), "missing required fact 'design_target'")


def test_a_plan_replaced_during_the_work_keeps_the_first_before_pictures(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    head = "0123456789abcdef" * 2 + "01234567"
    workspace.write(".git/HEAD", f"{head}\n")
    first_prompt = develop()
    workspace.write(".agent/PLAN.md", "Restyle the basket")
    workspace.write(".git/HEAD", f"{head[::-1]}\n")

    prompt = develop()

    handles = _URI.findall(prompt)
    assert handles == _URI.findall(first_prompt)
    assert all(_copy(workspace, uri).read_bytes().endswith(b"old look") for uri in handles)
    assert "for an earlier plan" not in first_prompt
    origin = r"for an earlier plan \(`plan-[0-9a-f]{12}`\) at commit `0123456789ab`"
    assert re.search(origin, prompt)


@pytest.mark.parametrize("captured", [True, False])
def test_a_resume_after_a_stop_in_the_first_development_run_captures_nothing(
    workspace: FsWorkspace,
    develop: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    captured: bool,
) -> None:
    def stopped(*_args: object, **_kwargs: object) -> object:
        (workspace.root / "page.png").write_bytes(_PNG + b"half done")
        raise KeyboardInterrupt

    working = workspace.read("capture.sh")
    if not captured:
        workspace.write("capture.sh", _CANNOT_CAPTURE)
    with monkeypatch.context() as patch:
        patch.setattr(runner, "execute_effect_with_optional_display", stopped)
        with pytest.raises(KeyboardInterrupt):
            develop()
    workspace.write("capture.sh", working)

    prompt = develop()

    if captured:
        handles = _URI.findall(prompt)
        assert len(handles) == 10
        assert all(_copy(workspace, uri).read_bytes().endswith(b"old look") for uri in handles)
    else:
        _assert_no_before(workspace, prompt, "before the first development run")


@pytest.mark.parametrize("landed_meanwhile", [False, True])
def test_a_stop_while_the_before_pictures_are_taken_costs_only_that_capture(
    workspace: FsWorkspace,
    develop: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    landed_meanwhile: bool,
) -> None:
    head = "0123456789abcdef" * 2 + "01234567"
    workspace.write(".git/HEAD", f"{head}\n")
    _stop_during_the_capture(workspace, develop, monkeypatch)
    look = b"old look"
    if landed_meanwhile:
        look, head = b"look from main", head[::-1]
        workspace.write(".git/HEAD", f"{head}\n")
        workspace.write(".agent/PLAN.md", "Restyle the basket")
        (workspace.root / "page.png").write_bytes(_PNG + look)

    prompt = develop()

    handles = _URI.findall(prompt)
    assert len(set(handles)) == 10
    assert all(_copy(workspace, uri).read_bytes().endswith(look) for uri in handles)
    assert f"HEAD was `{head[:12]}`" in prompt
    assert "for an earlier plan" not in prompt
    assert _URI.findall(develop()) == handles


def test_a_capture_that_fails_after_a_stopped_one_is_not_tried_again(
    workspace: FsWorkspace, develop: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _stop_during_the_capture(workspace, develop, monkeypatch)
    working = workspace.read("capture.sh")
    workspace.write("capture.sh", _CANNOT_CAPTURE)
    _assert_no_before(workspace, develop(), "before the first development run")
    workspace.write("capture.sh", working)

    _assert_no_before(workspace, develop(), "before the first development run")


def test_an_agent_whose_start_cannot_be_recorded_gets_no_later_before_pictures(
    workspace: FsWorkspace, develop: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def full_disk_once_captured(root: Path, start: DevelopmentStart) -> None:
        if not start.capturing and list((root / _BASELINES).glob("*.json")):
            raise OSError("No space left on device")
        save_development_start(root, start)

    with monkeypatch.context() as patch:
        patch.setattr(before_set, "save_development_start", full_disk_once_captured)
        develop()

    _assert_no_before(workspace, develop(), "no record of whether development had already")


def _stop_during_the_capture(
    workspace: FsWorkspace, develop: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def stopped_after_three(
        command: str, args: Sequence[str] = (), *, options: ProcessRunOptions | None = None
    ) -> ProcessResult:
        if _taken(workspace) == 3:
            raise KeyboardInterrupt
        return _capture_without_a_process(command, args, options=options)

    with monkeypatch.context() as patch:
        patch.setattr(
            "ralph.mcp.tools.workspace._media_capture.handle_media_capture",
            partial(handle_media_capture, executor=stopped_after_three),
        )
        with pytest.raises(KeyboardInterrupt):
            develop()


@pytest.mark.parametrize("left_by_an_older_version", [False, True])
def test_a_resume_in_development_with_a_set_and_uncommitted_changes_takes_no_new_set(
    workspace: FsWorkspace,
    develop: Callable[..., str],
    left_by_an_older_version: bool,
) -> None:
    first = _URI.findall(develop())
    workspace.write("shop.html", "changed and not committed")
    if left_by_an_older_version:
        workspace.remove(DEVELOPMENT_START_PATH)
    taken = _taken(workspace)
    baselines = sorted((workspace.root / _BASELINES).glob("*.json"))
    stopped = PipelineState(phase="development", phase_timings=(), run_id="first")
    checkpoint.save(stopped, workspace.root / ".agent/checkpoint.json")
    resumed = checkpoint.load(workspace.root / ".agent/checkpoint.json")

    prompt = develop(state=resumed)

    assert _taken(workspace) == taken
    if left_by_an_older_version:
        _assert_no_before(workspace, prompt, "no record of whether development had already")
    else:
        assert _URI.findall(prompt) == first
        assert sorted((workspace.root / _BASELINES).glob("*.json")) == baselines


def test_development_begun_by_an_older_version_gets_no_before_pictures_until_the_next_cycle(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    workspace.write(f"{_BASELINES}/an-older-run.json", "{}")

    _assert_no_before(workspace, develop(), "no record of whether development had already")

    finish_development(workspace.root)
    workspace.write(".agent/PLAN.md", "Restyle the basket")
    assert _URI.findall(develop())


def test_development_in_parallel_work_units_counts_as_started(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    assert not begin_development(workspace.root, commit="", parallel=True)

    _assert_no_before(workspace, develop(), "parallel work units")


def test_without_before_pictures_the_agent_reviews_the_current_ones_and_is_not_blocked(
    workspace: FsWorkspace, develop_with_real_captures: Callable[..., str]
) -> None:
    workspace.write("capture.sh", _CANNOT_CAPTURE)

    prompt = develop_with_real_captures()

    assert _URI.findall(prompt) == []
    assert "Ralph has no before pictures" in prompt
    assert "against the plan and the design intent alone" in prompt
    assert "no reason to report `blocked`" in prompt


def test_an_incomplete_capture_never_becomes_the_before_pictures(
    workspace: FsWorkspace, develop_with_real_captures: Callable[..., str]
) -> None:
    capture = workspace.read("capture.sh")
    workspace.write("capture.sh", f'[ "$RALPH_CAPTURE_STATE" = overflow ] && exit 3\n{capture}')

    prompt = develop_with_real_captures()

    _assert_no_before(workspace, prompt, "before the first development run")


def test_an_expired_before_picture_is_not_offered(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    handles = _URI.findall(develop())
    _copy(workspace, handles[0]).unlink()

    notice = before_set_notice(workspace)

    assert _URI.findall(notice) == handles[1:]
    assert "1 of the 10 before pictures can no longer be opened" in notice
    assert "no reason to report `blocked`" in notice


def test_many_later_captures_do_not_push_the_before_pictures_out(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    from ralph.mcp.multimodal.resources import MediaManifest
    from ralph.mcp.tools.workspace import register_media_capture_result
    from ralph.visual.capture_request import CaptureRequest
    from ralph.visual.policy_facts import parse_policy_facts

    handles = _URI.findall(develop())
    registry = json.loads(workspace.read(_REGISTRY))
    later = [
        {**registry["artifacts"][0], "artifact_id": f"later-{number}", "kept_for": ""}
        for number in range(256)
    ]
    registry["artifacts"] += later
    workspace.write(_REGISTRY, json.dumps(registry))
    facts = parse_policy_facts(workspace.read(DESIGN_SYSTEM_POLICY_RELPATH))
    result = handle_media_capture(
        workspace.root,
        run_id="agent",
        capture_request=CaptureRequest.build(
            target="/shop", viewports=facts.viewports, themes=facts.themes, states=facts.states
        ),
        design_capture_command="sh capture.sh",
        secret="secret",
        executor=_capture_without_a_process,
    )
    register_media_capture_result(MediaManifest(), workspace=workspace, result=result)

    rows = json.loads(workspace.read(_REGISTRY))["artifacts"]
    assert len(rows) == 256
    assert {cell.uri for cell in result.cells} <= {row["uri"] for row in rows}
    assert _URI.findall(before_set_notice(workspace)) == handles


@pytest.mark.parametrize("policy", [_FACTS, None])
def test_a_project_without_a_design_target_gets_no_capture_and_no_text(
    workspace: FsWorkspace, develop: Callable[..., str], policy: str | None
) -> None:
    if policy is None:
        shutil.rmtree(workspace.root / "docs")
    else:
        workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy)

    assert develop() == "Do the work.\n"
    assert before_set_notice(workspace) == ""
    assert _taken(workspace) == 0


def test_the_project_prompt_is_never_changed(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    workspace.write("PROMPT.md", "Mine")
    develop("PROMPT.md")
    assert workspace.read("PROMPT.md") == "Mine"


@pytest.mark.parametrize("damage", [b"{", b"\xff\xfe", b"[]"])
@pytest.mark.parametrize("file", [DEVELOPMENT_START_PATH, f"{_BASELINES}/*.json"])
def test_a_damaged_file_does_not_stop_the_development(
    workspace: FsWorkspace, develop: Callable[..., str], file: str, damage: bytes
) -> None:
    develop()
    [damaged] = workspace.root.glob(file)
    damaged.write_bytes(damage)

    _assert_no_before(workspace, develop(), "cannot be read")

    finish_development(workspace.root)
    workspace.write(".agent/PLAN.md", "Restyle the basket")
    assert _URI.findall(develop())


def test_a_new_task_after_a_stopped_run_gets_its_own_before_pictures(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    workspace.write("PROMPT.md", "Restyle the shop")
    materialized_prompt_copy_path(workspace.root).write_text("Restyle the shop")
    record_prompt_digest(workspace.root, "Restyle the shop")
    develop()
    workspace.write("PROMPT.md", "Restyle the basket")

    invalidate_pipeline_state_if_prompt_changed(workspace.root)
    workspace.write(".agent/PLAN.md", "Restyle the basket")

    [first, *_rest] = _URI.findall(develop())
    assert _copy(workspace, first).read_bytes().endswith(b"new look 0")


def test_the_before_pictures_outlast_the_byte_limit(
    workspace: FsWorkspace, develop: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    handles = _URI.findall(develop())
    limit = "ralph.mcp.tools.workspace._media_io.MEDIA_CACHE_MAX_TOTAL_BYTES"
    monkeypatch.setattr(limit, 4000)

    for number in range(30):
        workspace.write(f"notes{number}.pdf", f"%PDF-1.4 {number} " + "x" * 200)
        handle_read_media(
            MockSessionWithManifest("media.read"), workspace, {"path": f"notes{number}.pdf"}
        )

    copies = list((workspace.root / ".agent/tmp/media").iterdir())
    assert sum(copy.stat().st_size for copy in copies) <= 4000
    assert _URI.findall(before_set_notice(workspace)) == handles


def test_deleting_the_scratch_folder_during_development_brings_no_later_capture(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    develop()
    shutil.rmtree(workspace.root / ".agent/tmp")

    _assert_no_before(workspace, develop(), "its pictures were deleted")


def test_a_lost_record_is_noticed_from_the_checkpoint(
    workspace: FsWorkspace, develop: Callable[..., str]
) -> None:
    develop()
    shutil.rmtree(workspace.root / ".agent/tmp")
    (workspace.root / DEVELOPMENT_START_PATH).unlink()
    earlier_run = PhaseTimingRecord("development", 1, 0.0, timedelta(seconds=5), 5)
    state = PipelineState(phase="development").with_phase_timing(earlier_run)

    prompt = develop(state=state)

    _assert_no_before(workspace, prompt, "no record of whether development had already")


@pytest.fixture
def step(workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    context = make_display_context()
    monkeypatch.setattr(checkpoint, "save", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", lambda *_a, **_k: None)

    def run(phase: str, effect: object, event: object, bundle: PolicyBundle) -> None:
        for name in ("invoke_execute_effect_with_optional_display", "phase_event_after_agent_run"):
            monkeypatch.setattr(runner, name, lambda *_a, **_k: event)
        monkeypatch.setattr(runner, "call_determine_effect_from_policy", lambda *_a, **_k: effect)
        runner.run_pipeline_step(
            state=PipelineState(phase=phase),
            policy_bundle=bundle,
            workspace_scope=WorkspaceScope(workspace.root),
            config=UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}}),
            display=runner.ParallelDisplay(context),
            display_context=context,
            verbosity=Verbosity.QUIET,
            registry=MagicMock(),
            pipeline_subscriber=None,
            pipeline_deps=make_test_pipeline_deps(display_context=context),
            _cycle_sample_box=[None],
            _development_sample_box=[None],
        )

    return run


def test_only_the_commit_that_ends_the_cycle_ends_its_development(
    workspace: FsWorkspace, step: Callable[..., None]
) -> None:
    bundle = cached_default_policy_bundle()
    commit = CommitEffect(message_file="message")
    assert begin_development(workspace.root, commit="")
    workspace.write(".agent/PLAN.md", "Restyle the basket")

    step("development_commit", commit, runner.PipelineEvent.COMMIT_SUCCESS, bundle)
    assert not begin_development(workspace.root, commit="")

    step("development_final_commit", commit, runner.PipelineEvent.COMMIT_SUCCESS, bundle)
    assert begin_development(workspace.root, commit="")


def test_a_cycle_that_an_analysis_verdict_ends_also_ends_its_development(
    workspace: FsWorkspace, step: Callable[..., None]
) -> None:
    bundle = cached_default_policy_bundle()
    phases = dict(bundle.pipeline.phases)
    analysis = phases["development_analysis"]
    completed = analysis.decisions["completed"].model_copy(
        update={"increments_counter": "iteration"}
    )
    phases["development_analysis"] = analysis.model_copy(
        update={"decisions": {**analysis.decisions, "completed": completed}}
    )
    phases["development_final_commit"] = phases["development_final_commit"].model_copy(
        update={"commit_policy": None}
    )
    pipeline = bundle.pipeline.model_copy(update={"phases": phases, "lifecycle_phases": {}})
    assert begin_development(workspace.root, commit="")
    workspace.write(".agent/PLAN.md", "Restyle the basket")

    step(
        "development_analysis",
        InvokeAgentEffect(agent_name="dev", phase="development_analysis", prompt_file="a.md"),
        runner.PipelineEvent.ANALYSIS_SUCCESS,
        bundle.model_copy(update={"pipeline": pipeline}),
    )

    assert begin_development(workspace.root, commit="")


@pytest.mark.parametrize("begun", [True, False])
def test_an_expired_time_box_takes_no_pictures_for_the_commit_review(
    workspace: FsWorkspace,
    develop: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    begun: bool,
) -> None:
    if begun:
        develop()
    monkeypatch.setenv("RALPH_BROKER_SECRET", "secret")
    taken = _taken(workspace)
    before = _record_and_baselines(workspace)
    phases: list[str] = []

    def agent(effect: InvokeAgentEffect, *_args: object, **_kwargs: object) -> object:
        phases.append(effect.phase)
        return runner.PipelineEvent.AGENT_SUCCESS

    def effect_of(state: PipelineState, *_args: object, **_kwargs: object) -> object:
        return InvokeAgentEffect(agent_name="dev", phase=state.phase, prompt_file=_PROMPT)

    monkeypatch.setattr(runner, "execute_effect_with_optional_display", agent)
    monkeypatch.setattr(runner, "call_determine_effect_from_policy", effect_of)
    monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", lambda *_a, **_k: None)
    context = make_display_context()
    runner.run_pipeline_step(
        state=PipelineState(
            phase="development", dev_timebox_active=True, dev_timebox_consumed_seconds=1e6
        ),
        policy_bundle=cached_default_policy_bundle(),
        workspace_scope=WorkspaceScope(workspace.root),
        config=UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}}),
        display=runner.ParallelDisplay(context),
        display_context=context,
        verbosity=Verbosity.QUIET,
        registry=MagicMock(),
        pipeline_subscriber=None,
        pipeline_deps=make_test_pipeline_deps(display_context=context),
        _cycle_sample_box=[None],
        _development_sample_box=[None],
    )

    assert phases == ["development_commit_review"]
    assert _record_and_baselines(workspace) == before
    assert _taken(workspace) == taken


def _record_and_baselines(workspace: FsWorkspace) -> dict[Path, bytes]:
    files = [
        workspace.root / DEVELOPMENT_START_PATH,
        *(workspace.root / _BASELINES).glob("*.json"),
    ]
    return {path: path.read_bytes() for path in files if path.exists()}
