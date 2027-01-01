from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.mcp.tools.workspace import handle_media_capture, handle_media_capture_tool
from ralph.pipeline import runner
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.project_policy.capture_failure_record import (
    capture_block_notice,
    check_recorded_capture_failure,
)
from ralph.visual.capture_request import CaptureRequest
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH, parse_policy_facts
from ralph.workspace import WorkspaceScope
from tests._capture_project import (
    WRITES_A_PICTURE,
    project_whose_capture_writes_a_folder,
    take_pictures,
)
from tests.mock_session_with_manifest import MockSessionWithManifest

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from ralph.workspace import FsWorkspace

_BROKEN = "1440x900 light error"
_WHY = "renderer exited with returncode=1: not ready"
_FAILS_FOR_ONE = (
    '[ "$RALPH_CAPTURE_VIEWPORT_WIDTH $RALPH_CAPTURE_STATE" = "1440 error" ] '
    "&& { echo not ready >&2; exit 1; }\n" + WRITES_A_PICTURE
)
_FAILS_FOR_BOTH_SIZES = (
    '[ "$RALPH_CAPTURE_STATE" = error ] && { echo not ready >&2; exit 1; }\n' + WRITES_A_PICTURE
)
_NOTHING_LISTENS = (
    'echo "nothing answered at http://localhost:3000 for $RALPH_CAPTURE_CELL_ID" >&2; exit 7\n'
)


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="WARNING")
    yield lines
    logger.remove(sink)


@pytest.fixture
def workspace(tmp_path: Path) -> FsWorkspace:
    return project_whose_capture_writes_a_folder(tmp_path)


def _capture(workspace: FsWorkspace, script: str, target: str = "/shop") -> bool:
    workspace.write("capture.sh", script)
    session = MockSessionWithManifest("media.capture", broker_secret="secret")
    return handle_media_capture_tool(session, workspace, {"target": target}).is_error


def test_a_failed_picture_is_named_until_the_agents_own_capture_takes_it(
    workspace: FsWorkspace,
) -> None:
    assert _capture(workspace, _FAILS_FOR_ONE)
    assert f"{_BROKEN}: {_WHY}" in capture_block_notice(workspace)
    assert _capture(workspace, _FAILS_FOR_ONE)
    assert f"{_BROKEN}: {_WHY}" in capture_block_notice(workspace)

    assert not _capture(workspace, WRITES_A_PICTURE)

    assert capture_block_notice(workspace) == ""


def test_every_picture_that_failed_in_one_call_is_named(workspace: FsWorkspace) -> None:
    assert _capture(workspace, _FAILS_FOR_BOTH_SIZES)

    named = capture_block_notice(workspace)
    assert f"{_BROKEN}: {_WHY}" in named
    assert f"375x812 light error: {_WHY}" in named


def test_another_page_leaves_the_record_of_the_declared_one_alone(workspace: FsWorkspace) -> None:
    _capture(workspace, _FAILS_FOR_ONE)
    named = capture_block_notice(workspace)

    assert not _capture(workspace, WRITES_A_PICTURE, target="/about")

    assert capture_block_notice(workspace) == named != ""


def test_another_page_that_fails_is_not_recorded(workspace: FsWorkspace) -> None:
    assert not _capture(workspace, WRITES_A_PICTURE)
    assert _capture(workspace, _FAILS_FOR_ONE, target="/about")

    assert workspace.exists(DESIGN_SYSTEM_POLICY_RELPATH)
    assert capture_block_notice(workspace) == ""


def test_an_agent_without_a_running_server_blames_no_command(workspace: FsWorkspace) -> None:
    workspace.write("capture.sh", _NOTHING_LISTENS)

    is_error, reply = take_pictures(workspace)

    assert is_error
    assert "nothing answered at http://localhost:3000" in str(reply)
    assert capture_block_notice(workspace) == ""
    assert check_recorded_capture_failure(workspace) == []


def test_ralphs_own_failed_run_asks_for_the_command_to_be_corrected(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace.write("capture.sh", _NOTHING_LISTENS)
    workspace.write(".agent/PLAN.md", "Restyle the shop")
    monkeypatch.setenv("RALPH_BROKER_SECRET", "secret")
    monkeypatch.setattr(
        runner,
        "execute_effect_with_optional_display",
        lambda *_args, **_kwargs: runner.PipelineEvent.AGENT_SUCCESS,
    )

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
        run_id="a-run",
    )
    asked = capture_block_notice(workspace)
    take_pictures(workspace)

    assert "Correct the `RALPH-FACT: design_capture_command:` line" in asked
    assert capture_block_notice(workspace) == asked
    assert len(check_recorded_capture_failure(workspace)) == 1


def test_a_call_in_which_every_picture_fails_leaves_the_record_alone(
    workspace: FsWorkspace,
) -> None:
    _capture(workspace, _FAILS_FOR_ONE)
    named = capture_block_notice(workspace)

    assert _capture(workspace, _NOTHING_LISTENS)

    assert capture_block_notice(workspace) == named != ""


def test_a_call_with_many_failures_is_one_line_and_said_once(
    workspace: FsWorkspace, warnings: list[str]
) -> None:
    workspace.write("capture.sh", _NOTHING_LISTENS)

    take_pictures(workspace)
    take_pictures(workspace)

    (line,) = warnings
    assert "10 of the 10 pictures" in line
    assert line.count("nothing answered at") == 1

    workspace.write("capture.sh", "echo no browser found >&2; exit 1\n")
    take_pictures(workspace)

    assert "no browser found" in warnings[-1]
    assert len(warnings) == 2


@pytest.mark.parametrize(
    ("command", "script", "why"),
    [
        ("sh capture.sh", "exit 7", "renderer exited with returncode=7: <no output>"),
        ("sh capture.sh", "kill -9 $$", "renderer exited with returncode=-9: <no output>"),
        ("no-such-capture-program capture.sh", "", "renderer invocation raised: "),
    ],
)
def test_a_capture_that_dies_without_a_word_still_has_a_reason(
    workspace: FsWorkspace, warnings: list[str], command: str, script: str, why: str
) -> None:
    policy = workspace.read(DESIGN_SYSTEM_POLICY_RELPATH)
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy.replace("sh capture.sh", command))
    workspace.write("capture.sh", script)

    is_error, reply = take_pictures(workspace)

    assert is_error
    assert why in str(reply)
    (line,) = [line for line in warnings if "an agent asked for" in line]
    assert why in line


def test_a_capture_that_takes_too_long_says_so(workspace: FsWorkspace) -> None:
    workspace.write("capture.sh", "exec sleep 30\n")
    policy = parse_policy_facts(workspace.read(DESIGN_SYSTEM_POLICY_RELPATH))
    request = CaptureRequest.build(
        target=policy.target, viewports=policy.viewports, themes=policy.themes, states=policy.states
    )

    with pytest.raises(RuntimeError, match="time limit; Ralph Workflow allows 0.2 s per picture"):
        handle_media_capture(
            workspace.root,
            run_id="a-run",
            capture_request=request,
            design_capture_command=policy.design_capture_command,
            secret="secret",
            per_cell_timeout_seconds=0.2,
        )
