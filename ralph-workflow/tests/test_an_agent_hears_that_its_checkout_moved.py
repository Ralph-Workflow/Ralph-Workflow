from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from git import Repo

from ralph.agents.invoke import AgentInvocationError, InvokeOptions
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.git.git_command_queue import route_git_method
from ralph.git.git_run_result import GitRunResult
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.runtime import JsonRpcRequest, McpServer, ServerState
from ralph.mcp.tools.bridge import build_ralph_tool_registry
from ralph.pipeline import effect_executor, runner
from ralph.pipeline.auto_integrate_catchup import (
    CATCHUP_FAST_FORWARDED,
    AgentPhaseActivity,
    attempt_catchup_fast_forward,
)
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import PipelineEvent
from ralph.policy.loader import cached_default_policy_bundle
from ralph.workspace.checkout_moves import (
    begin_agent_work,
    prompt_naming_the_move,
    record_checkout_move,
    take_untold_move,
)
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

_A, _B, _C, _D, _E = (letter * 40 for letter in "abcde")
_FILES = {(_A, _B): 153, (_B, _C): 1, (_A, _C): 154, (_D, _A): 7, (_D, _E): 3}


def _move(root: Path, old: str, new: str) -> None:
    record_checkout_move(root, old, new, lambda first, last: _FILES.get((first, last), 0))


def _tool_replies(root: Path, calls: int) -> list[str]:
    session = AgentSession(
        session_id="s", run_id="r", drain="development", capabilities={"WorkspaceRead"}
    )
    workspace = FsWorkspace(root)
    server = McpServer(session, workspace, build_ralph_tool_registry(session, workspace))
    replies = []
    for call in range(calls):
        response, _ = server.handle_request(
            JsonRpcRequest(
                jsonrpc="2.0",
                method="tools/call",
                msg_id=str(call),
                params={"name": "read_file", "arguments": {"path": "app.txt"}},
            ),
            ServerState.RUNNING,
        )
        assert response is not None
        replies.append(str(response.result))
    return replies


def _commit(repo: Repo, message: str) -> str:
    route_git_method(repo, "add", ("-A",))
    route_git_method(repo, "commit", ("-q", "-m", message))
    return str(route_git_method(repo, "rev_parse", ("HEAD",))).strip()


def _checkout_behind_main(tmp_path: Path) -> tuple[Path, str, str]:
    main = tmp_path / "main"
    main.mkdir()
    repo = Repo.init(main, initial_branch="main")
    with repo.config_writer() as config:
        config.set_value("user", "name", "Ralph Test")
        config.set_value("user", "email", "test@ralph.internal")
    (main / "app.txt").write_text("v1\n", encoding="utf-8")
    old = _commit(repo, "base")
    feature = tmp_path / "wt-feature"
    route_git_method(repo, "worktree", ("add", "-q", "-b", "feature", str(feature)))
    for name in ("app.txt", "added.txt"):
        (main / name).write_text("v2\n", encoding="utf-8")
    new = _commit(repo, "another worktree lands")
    return feature, old, new


def _catch_up(feature: Path) -> str:
    phases = AgentPhaseActivity()
    integrate = UnifiedConfig.model_validate(
        {
            "general": {
                "auto_integrate_enabled": True,
                "auto_integrate_remote_enabled": False,
                "auto_integrate_target": "main",
            }
        }
    )
    with phases.agent_phase(feature):
        return attempt_catchup_fast_forward(integrate, feature, agent_phases=phases)


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(15)
def test_a_catch_up_during_a_phase_is_named_in_the_next_tool_reply(tmp_path: Path) -> None:
    feature, old, new = _checkout_behind_main(tmp_path)

    begin_agent_work(feature, "development", "execution")

    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED
    first, second = _tool_replies(feature, 2)
    assert f"moved this checkout from {old[:7]} to {new[:7]} at " in first
    assert "2 files changed" in first
    assert "Your uncommitted changes were kept" in first
    assert "A check that was running at that time proves neither commit" in first
    assert "moved this checkout" not in second


def test_moves_before_the_next_reply_become_one_notice(tmp_path: Path) -> None:
    begin_agent_work(tmp_path, "development", "execution")
    _move(tmp_path, _A, _B)
    _move(tmp_path, _B, _C)

    notice = take_untold_move(tmp_path)

    assert re.search(r"from a{7} to c{7} at \d\d:\d\d .*: 154 files changed", notice)
    assert "`git diff --name-only aaaaaaa ccccccc`" in notice
    assert take_untold_move(tmp_path) == ""


def test_a_later_move_is_told_from_where_the_agent_was_last_told(tmp_path: Path) -> None:
    begin_agent_work(tmp_path, "development", "execution")
    _move(tmp_path, _A, _B)
    assert "from aaaaaaa to bbbbbbb" in take_untold_move(tmp_path)
    _move(tmp_path, _B, _C)

    notice = take_untold_move(tmp_path)

    assert "from bbbbbbb to ccccccc" in notice
    assert "1 file changed" in notice


def test_a_move_that_changes_no_file_is_not_told(tmp_path: Path) -> None:
    begin_agent_work(tmp_path, "development", "execution")
    _move(tmp_path, _C, _A)
    (tmp_path / "PROMPT.md").write_text("build it", encoding="utf-8")

    assert take_untold_move(tmp_path) == ""
    assert prompt_naming_the_move(tmp_path, "PROMPT.md") == "PROMPT.md"


def test_an_unknown_number_of_files_is_called_unknown(tmp_path: Path) -> None:
    begin_agent_work(tmp_path, "development", "execution")
    record_checkout_move(tmp_path, _A, _B, lambda *_: None)

    assert "the number of changed files is unknown" in take_untold_move(tmp_path)


def test_a_damaged_note_does_not_stop_the_tool_reply(tmp_path: Path) -> None:
    begin_agent_work(tmp_path, "development", "execution")
    _move(tmp_path, _A, _B)
    for note in (tmp_path / ".agent/tmp").glob("checkout_move*.json"):
        note.write_text("{", encoding="utf-8")

    assert take_untold_move(tmp_path) == ""
    _move(tmp_path, _A, _B)
    begin_agent_work(tmp_path, "development", "execution")
    _move(tmp_path, _A, _B)
    assert "153 files changed" in take_untold_move(tmp_path)


def _prompt_of_an_agent(root: Path, *, session_id: str | None = None) -> str:
    prompt = root / "PROMPT.md"
    prompt.write_text("build it", encoding="utf-8")
    seen: list[str] = []

    def invoke(
        _config: AgentConfig, prompt_file: str, *, options: InvokeOptions | None = None
    ) -> Iterator[object]:
        del options
        seen.append((root / prompt_file).read_text(encoding="utf-8"))
        return iter(['{"type":"result"}'])

    _RegistryFactory._agent_config = AgentConfig(cmd="claude", output_flag="--json-stream")
    display_context = make_display_context()
    effect_executor.execute_agent_effect(
        InvokeAgentEffect(agent_name="claude", phase="development", prompt_file=str(prompt)),
        UnifiedConfig(general=GeneralConfig(max_retries=0)),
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
        session_id=session_id,
    )
    return seen[0]


def test_an_agent_that_starts_after_the_move_reads_it_in_its_prompt(tmp_path: Path) -> None:
    begin_agent_work(tmp_path, "development", "execution")
    assert "moved this checkout" not in _prompt_of_an_agent(tmp_path)
    _move(tmp_path, _A, _B)
    assert "153 files changed" in take_untold_move(tmp_path)
    _move(tmp_path, _B, _C)

    prompt = _prompt_of_an_agent(tmp_path)

    assert prompt.startswith("build it")
    assert "from aaaaaaa to ccccccc" in prompt
    assert take_untold_move(tmp_path) == ""


def test_a_resumed_session_hears_only_what_it_was_not_told(tmp_path: Path) -> None:
    begin_agent_work(tmp_path, "development", "execution")
    _move(tmp_path, _A, _B)

    assert "moved this checkout" not in _prompt_of_an_agent(tmp_path, session_id="sess-1")
    assert "from aaaaaaa to bbbbbbb" in take_untold_move(tmp_path)


def _told_in_each_phase(
    root: Path, monkeypatch: pytest.MonkeyPatch, phases: dict[str, tuple[str, str] | None]
) -> list[str]:
    told: list[str] = []

    def agent(effect: InvokeAgentEffect, *_args: object, **_kwargs: object) -> PipelineEvent:
        prompt = prompt_naming_the_move(root, str(root / "PROMPT.md"))
        told.append((root / prompt).read_text(encoding="utf-8"))
        move = phases[effect.phase]
        if move is not None:
            _move(root, *move)
        return PipelineEvent.AGENT_FAILURE

    monkeypatch.setattr(runner, "execute_agent_effect", agent)
    (root / "PROMPT.md").write_text("build it", encoding="utf-8")
    display_context = make_display_context()
    for phase in phases:
        runner.execute_effect(
            InvokeAgentEffect(agent_name="claude", phase=phase, prompt_file="PROMPT.md"),
            UnifiedConfig(general=GeneralConfig()),
            WorkspaceScope(root),
            policy_bundle=cached_default_policy_bundle(),
            pipeline_deps=make_test_pipeline_deps(display_context, bridge=_FakeMcpBridge()),
            display_context=display_context,
        )
    return told


def test_an_analysis_reads_which_changes_are_not_the_developers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    begin_agent_work(tmp_path, "planning", "execution")
    _move(tmp_path, _D, _A)
    begin_agent_work(tmp_path, "development", "execution")
    _move(tmp_path, _A, _B)

    development, commit_review, analysis, next_round = _told_in_each_phase(
        tmp_path,
        monkeypatch,
        {
            "development": (_B, _C),
            "development_commit_review": None,
            "development_analysis": (_D, _E),
            "planning": None,
        },
    )

    assert "from aaaaaaa to bbbbbbb" in development
    assert commit_review == next_round == "build it"
    assert re.search(
        r"During the work you review, .* from a{7} to c{7} in 2 moves, the last at \d\d:\d\d: "
        r"154 files changed\. These are changes from others, not by the developer",
        analysis,
    )
    assert analysis.count("moved this checkout") == 1


def test_a_commit_between_two_moves_keeps_them_apart(tmp_path: Path) -> None:
    begin_agent_work(tmp_path, "development", "execution")
    _move(tmp_path, _A, _B)
    begin_agent_work(tmp_path, "development_commit", "commit")
    _move(tmp_path, _D, _E)
    begin_agent_work(tmp_path, "development_analysis", "analysis")
    assert take_untold_move(tmp_path) == ""
    (tmp_path / "PROMPT.md").write_text("check it", encoding="utf-8")

    prompt = (tmp_path / prompt_naming_the_move(tmp_path, "PROMPT.md")).read_text(encoding="utf-8")

    assert "from aaaaaaa to bbbbbbb at " in prompt
    assert "from ddddddd to eeeeeee at " in prompt


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(15)
def test_a_count_that_runs_out_of_time_still_leaves_a_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feature, old, new = _checkout_behind_main(tmp_path)

    def slow_diff(
        args: Sequence[str], *, cwd: Path | None, label: str, options: GitRunOptions | None = None
    ) -> GitRunResult:
        if label == "catchup-changed-files":
            return GitRunResult(tuple(args), 124, "app.txt\0", "timed out")
        return run_git(args, cwd=cwd, label=label, options=options)

    begin_agent_work(feature, "development", "execution")
    monkeypatch.setattr("ralph.pipeline.catchup_local_copies.run_git", slow_diff)

    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED
    notice = take_untold_move(feature)
    assert f"from {old[:7]} to {new[:7]}" in notice
    assert "the number of changed files is unknown" in notice
