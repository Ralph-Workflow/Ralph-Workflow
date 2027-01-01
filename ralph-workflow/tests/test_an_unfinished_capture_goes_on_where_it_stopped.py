from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

from ralph.config.enums import AgentTransport
from ralph.mcp.server import wire_evidence_for
from ralph.mcp.session_plan import build_session_mcp_plan
from ralph.mcp.tools.reply_budget import REPLY_BUDGET_ENV, reply_budget_seconds
from ralph.mcp.tools.workspace import handle_media_capture_tool, handle_read_media
from ralph.mcp.tools.workspace.unfinished_capture import project_state
from ralph.policy.models import AgentChainConfig, AgentDrainConfig, AgentsPolicy
from ralph.project_policy import markers
from ralph.project_policy.capture_failure_record import (
    capture_block_notice,
    check_recorded_capture_failure,
    report_capture_failure,
)
from ralph.timeout_defaults import EXEC_SOFT_REPLY_BUDGET_MS
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH
from ralph.workspace import FsWorkspace
from tests.mock_session_with_manifest import MockSessionWithManifest
from tests.test_pending_merge_commit_recovery import _git

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_SECRET = "secret"
_AGENTS_POLICY = AgentsPolicy(
    agent_chains={"development": AgentChainConfig(agents=["any"], max_retries=1, retry_delay_ms=0)},
    agent_drains={"development": AgentDrainConfig(chain="development", drain_class="development")},
)
_PAGE = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"
    + (375).to_bytes(4, "big")
    + (812).to_bytes(4, "big")
    + b"0" * 9
)
_CAPTURE = (
    'picture="$RALPH_CAPTURE_VIEWPORT_WIDTH $RALPH_CAPTURE_STATE"\n'
    'echo "$picture" >> .agent/taken\n'
    'if [ "$picture" = "$(cat .agent/fails)" ]; then echo broken >&2; exit 1; fi\n'
    'cat page.png > "$RALPH_CAPTURE_OUTPUT"\n'
)
_STATES = ["default", "empty", "loading", "error", "overflow"]
_PICTURES = [f"{width} {state}" for width in (375, 1440) for state in _STATES]


class _Project:
    def __init__(self, root: Path) -> None:
        self.workspace = FsWorkspace(root)
        self.session = MockSessionWithManifest("media.capture", broker_secret=_SECRET)
        self.seconds_per_picture = 0.0
        self.workspace.write(
            DESIGN_SYSTEM_POLICY_RELPATH,
            "# Design system\n\n"
            "RALPH-FACT: design_capture_command: sh capture.sh\n"
            "RALPH-FACT: design_target: /shop\n"
            "RALPH-FACT: viewports: 375x812, 1440x900\n"
            "RALPH-FACT: themes: light\n"
            f"RALPH-FACT: states: {', '.join(_STATES)}\n",
        )
        (root / "page.png").write_bytes(_PAGE)
        self.workspace.write("capture.sh", _CAPTURE)
        self.fail_at("")

    def fail_at(self, picture: str) -> None:
        self.workspace.write(".agent/fails", picture)

    def _clock(self) -> float:
        taken = self.workspace.root / ".agent/taken"
        return self.seconds_per_picture * (
            len(taken.read_text(encoding="utf-8").splitlines()) if taken.exists() else 0
        )

    def capture(self, target: str = "/shop") -> tuple[dict[str, object], list[str]]:
        (self.workspace.root / ".agent/taken").unlink(missing_ok=True)
        result = handle_media_capture_tool(
            self.session, self.workspace, {"target": target}, clock=self._clock
        )
        reply: dict[str, object] = json.loads(result.content[0].text)
        assert result.is_error is ("incomplete_set" in reply)
        taken = self.workspace.root / ".agent/taken"
        return reply, taken.read_text(encoding="utf-8").splitlines() if taken.exists() else []


@pytest.fixture
def project(tmp_git_repo: Path) -> _Project:
    project = _Project(tmp_git_repo)
    _git(tmp_git_repo, "add", "capture.sh", "page.png")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "page")
    return project


def test_one_failed_picture_does_not_stop_the_rest(project: _Project) -> None:
    project.fail_at("375 empty")

    reply, taken = project.capture()

    assert taken == _PICTURES
    assert reply["incomplete_set"] == "9 of 10 pictures, 1 failed, 0 not attempted"
    assert reply["failed_picture"]["state"] == "empty"
    assert "not_attempted" not in reply


def test_every_failed_picture_is_named_with_its_error(project: _Project) -> None:
    (project.workspace.root / "page.png").write_bytes(b"no picture")

    reply, _ = project.capture()

    assert reply["incomplete_set"] == "0 of 10 pictures, 10 failed, 0 not attempted"
    failed = [reply["failed_picture"], *reply["other_failed_pictures"]]
    assert [picture["state"] for picture in failed] == _STATES * 2
    assert all(picture["error"] for picture in failed)


def test_a_repeat_takes_only_the_missing_picture_and_says_which_are_older(
    project: _Project,
) -> None:
    project.fail_at("375 empty")
    first, _ = project.capture()
    assert "takes only the missing pictures" in first["next_step"]
    assert "stay as they are, even if you rebuild or restart the app" in first["next_step"]
    project.fail_at("")

    reply, taken = project.capture()

    assert taken == ["375 empty"]
    rows = reply["captures"]
    assert len(rows) == 10
    assert ["from_an_earlier_call" not in row for row in rows].index(True) == 1
    assert sum("from_an_earlier_call" in row for row in rows) == 9
    assert "incomplete_set" not in reply
    assert reply["older_pictures"].startswith("9 of 10 pictures are from an earlier call.")
    assert wire_evidence_for(
        project.workspace.root, "test-run", tool_name="media_capture", secret=_SECRET
    )
    whole, taken = project.capture()
    assert taken == _PICTURES
    assert "older_pictures" not in whole


@pytest.mark.parametrize(
    "change", ["tracked", "untracked", "same time", "commit", "picture", "policy"]
)
def test_any_change_in_between_takes_the_whole_set_again(project: _Project, change: str) -> None:
    root = project.workspace.root
    (root / "page.png").write_bytes(_PAGE + b"0")
    (root / "new.css").write_text("a", encoding="utf-8")
    project.fail_at("375 empty")
    first, _ = project.capture()
    project.fail_at("")
    if change == "tracked":
        (root / "page.png").write_bytes(_PAGE + b"1")
    elif change == "untracked":
        (root / "new.css").write_text("bc", encoding="utf-8")
    elif change == "same time":
        before = (root / "new.css").stat()
        (root / "new.css").write_text("b", encoding="utf-8")
        os.utime(root / "new.css", ns=(before.st_atime_ns, before.st_mtime_ns))
    elif change == "commit":
        _git(root, "commit", "--quiet", "--allow-empty", "-m", "next")
    elif change == "policy":
        policy = root / DESIGN_SYSTEM_POLICY_RELPATH
        policy.write_text(policy.read_text(encoding="utf-8") + "\nMore.\n", encoding="utf-8")
    else:
        for picture in (root / ".agent").rglob("*.png"):
            picture.write_bytes(_PAGE + b"2")
    assert len(first["captures"]) == 9

    reply, taken = project.capture()

    assert taken == _PICTURES
    assert not any("from_an_earlier_call" in row for row in reply["captures"])


def test_a_second_change_in_a_folder_of_a_larger_repository_takes_the_whole_set_again(
    tmp_git_repo: Path,
) -> None:
    (tmp_git_repo / "web").mkdir()
    project = _Project(tmp_git_repo / "web")
    page = project.workspace.root / "page.png"
    _git(tmp_git_repo, "add", "web/capture.sh", "web/page.png")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "page")
    page.write_bytes(_PAGE + b"1")
    project.fail_at("375 empty")
    project.capture()
    project.fail_at("")
    page.write_bytes(_PAGE + b"2")

    assert project.capture()[1] == _PICTURES


def test_a_change_while_the_pictures_are_taken_keeps_none_of_them(project: _Project) -> None:
    project.workspace.write("capture.sh", f'echo "$RALPH_CAPTURE_STATE" >> seen\n{_CAPTURE}')
    project.fail_at("375 empty")

    reply, _ = project.capture()

    assert "captures the whole set again" in reply["next_step"]
    (project.workspace.root / "seen").unlink()
    assert project.capture()[1] == _PICTURES


def test_another_target_shares_no_picture(project: _Project) -> None:
    project.fail_at("375 empty")
    project.capture()

    assert project.capture("/cart")[1] == _PICTURES


def test_the_call_answers_before_the_client_gives_up_and_the_next_one_goes_on(
    project: _Project,
) -> None:
    project.seconds_per_picture = 8

    first, taken = project.capture()

    assert taken == _PICTURES[:6]
    assert first["incomplete_set"] == "6 of 10 pictures, 0 failed, 4 not attempted"
    assert "failed_picture" not in first
    assert first["not_attempted"].startswith("1440x900 light empty, 1440x900 light loading, ")
    assert first["next_step"].startswith("The time for one call is used up. Call media_capture")
    opened = handle_read_media(
        MockSessionWithManifest("media.read"),
        project.workspace,
        {"path": first["captures"][0]["uri"]},
    )
    assert not opened.is_error
    assert not wire_evidence_for(
        project.workspace.root, "test-run", tool_name="media_capture", secret=_SECRET
    )

    second, taken = project.capture()

    assert taken == _PICTURES[6:]
    assert "incomplete_set" not in second
    assert len(second["captures"]) == 10


def test_pictures_not_tried_yet_come_before_the_one_that_failed(project: _Project) -> None:
    project.seconds_per_picture = 8
    project.fail_at("375 default")
    first, _ = project.capture()
    assert first["incomplete_set"] == "5 of 10 pictures, 1 failed, 4 not attempted"

    second, taken = project.capture()

    assert taken == [*_PICTURES[6:], "375 default"]
    assert "once more" in first["next_step"]
    assert "once more" not in second["next_step"]


def test_a_picture_that_fails_for_the_first_time_may_be_repeated_once(project: _Project) -> None:
    project.seconds_per_picture = 8
    project.fail_at("1440 error")
    project.capture()

    second, taken = project.capture()
    third, taken_again = project.capture()

    assert taken == _PICTURES[6:]
    assert second["incomplete_set"] == "9 of 10 pictures, 1 failed, 0 not attempted"
    assert "Call media_capture once more" in second["next_step"]
    assert taken_again == ["1440 error"]
    assert "Do not call media_capture again" in third["next_step"]


def test_a_call_that_finished_no_new_picture_ends_the_repeats(project: _Project) -> None:
    project.seconds_per_picture = 50
    project.fail_at("375 empty")
    project.capture()

    reply, taken = project.capture()

    assert taken == ["375 empty"]
    assert reply["incomplete_set"] == "1 of 10 pictures, 1 failed, 8 not attempted"
    assert "Do not call media_capture again" in reply["next_step"]


def test_a_failure_is_remembered_while_the_others_are_taken(project: _Project) -> None:
    project.seconds_per_picture = 20
    project.fail_at("375 default")
    while "not_attempted" in (reply := project.capture()[0]):
        assert "Call media_capture once more" in reply["next_step"]

    assert reply["incomplete_set"] == "9 of 10 pictures, 1 failed, 0 not attempted"
    assert "Do not call media_capture again" in reply["next_step"]


def test_a_call_that_got_further_may_be_followed_by_another(project: _Project) -> None:
    project.seconds_per_picture = 20
    project.capture()

    second, taken = project.capture()

    assert taken == _PICTURES[3:6]
    assert "takes only the missing pictures" in second["next_step"]


def test_calls_that_always_begin_again_end_with_the_advice_to_go_on(
    project: _Project,
) -> None:
    project.seconds_per_picture = 20
    project.workspace.write("capture.sh", f'echo "$RALPH_CAPTURE_STATE" >> seen\n{_CAPTURE}')
    project.capture()

    reply, _ = project.capture()

    assert "incomplete 2 times in a row" in reply["next_step"]
    assert "git could not confirm" in reply["next_step"]
    assert "Do not call media_capture again" in reply["next_step"]

    project.fail_at("375 empty")
    failed_once = project.capture()[0]["next_step"]

    assert "this time these pictures failed: 375x812 light empty" in failed_once
    assert "has failed" not in failed_once


def test_a_client_that_waits_longer_gets_more_in_one_call(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.seconds_per_picture = 20
    plan = build_session_mcp_plan(
        transport=AgentTransport.OPENCODE,
        drain="development",
        workspace_path=project.workspace.root,
        agents_policy=_AGENTS_POLICY,
    )
    monkeypatch.setenv(REPLY_BUDGET_ENV, (plan.server_env or {})[REPLY_BUDGET_ENV])

    reply, taken = project.capture()

    assert taken == _PICTURES
    assert "incomplete_set" not in reply


def test_clients_without_a_limit_of_their_own_get_the_shared_one(tmp_path: Path) -> None:
    plan = build_session_mcp_plan(
        transport=AgentTransport.CODEX,
        drain="development",
        workspace_path=tmp_path,
        agents_policy=_AGENTS_POLICY,
    )

    assert REPLY_BUDGET_ENV not in (plan.server_env or {})
    assert reply_budget_seconds({}) == EXEC_SOFT_REPLY_BUDGET_MS / 1000
    assert reply_budget_seconds({REPLY_BUDGET_ENV: "1500"}) == 1.5


def test_a_state_that_git_cannot_describe_fully_is_unknown(tmp_git_repo: Path) -> None:
    assert project_state(tmp_git_repo, "x") is not None
    assert project_state(tmp_git_repo, "x") != project_state(tmp_git_repo, "y")
    inner = tmp_git_repo / "inner"
    inner.mkdir()
    _git(inner, "init", "--quiet")
    assert project_state(tmp_git_repo, "x") is None
    (inner / "page.css").write_text("a", encoding="utf-8")
    _git(inner, "add", "page.css")
    _git(inner, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "inner")
    _git(tmp_git_repo, "add", "inner")
    assert project_state(tmp_git_repo, "x") is not None
    (inner / "page.css").write_text("b", encoding="utf-8")
    assert project_state(tmp_git_repo, "x") is None
    (tmp_git_repo / ".git/index").write_bytes(b"damaged")
    assert project_state(tmp_git_repo, "x") is None


def test_pictures_of_an_earlier_call_do_not_count_as_taken_now(project: _Project) -> None:
    project.workspace.write(
        "capture.sh", "[ -e .agent/down ] && { echo nothing answered >&2; exit 7; }\n" + _CAPTURE
    )
    project.fail_at("375 empty")
    project.capture()
    named = capture_block_notice(project.workspace)
    project.workspace.write(".agent/down", "")

    reply, _ = project.capture()

    assert "older_pictures" in reply
    assert "375x812 light empty: renderer exited with returncode=1: broken" in named
    assert capture_block_notice(project.workspace) == named


def test_a_call_cut_off_in_its_first_picture_settles_nothing(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(REPLY_BUDGET_ENV, "20000")
    workspace = project.workspace
    report_capture_failure(workspace.root, "sh capture.sh", "renderer exited with returncode=7")
    asked = capture_block_notice(workspace)
    workspace.write("capture.sh", "echo x >> .agent/taken\necho slow >&2\nexit 1\n")
    project.seconds_per_picture = 10000

    reply, _ = project.capture()

    assert reply["incomplete_set"] == "0 of 10 pictures, 0 failed, 10 not attempted"
    assert "Correct the `RALPH-FACT: design_capture_command:` line" in asked
    assert capture_block_notice(workspace) == asked
    assert len(check_recorded_capture_failure(workspace)) == 1
    assert not workspace.exists(markers.CAPTURED_PICTURES_REL_PATH)
