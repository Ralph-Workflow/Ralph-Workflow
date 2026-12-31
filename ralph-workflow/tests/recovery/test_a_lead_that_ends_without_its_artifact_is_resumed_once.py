from __future__ import annotations

import json
import sqlite3
from contextlib import nullcontext
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from ralph.agents.completion_signals import CompletionSignals
from ralph.agents.execution_state import OpenCodeExecutionStrategy
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    AgentInactivityTimeoutError,
    BuildCommandOptions,
    CompletionCheckOptions,
    InvokeOptions,
    OpenCodeResumableExitError,
    TerminationRecorder,
    build_command,
    check_process_result,
)
from ralph.agents.invoke.opencode_subagent_sessions.aborted_subagents import aborted_subagent_titles
from ralph.agents.registry import AgentRegistry
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.phases.required_artifacts import RequiredArtifact, resolve_phase_required_artifact
from ralph.pipeline.agent_retry_decision import resolve_retry_intent
from ralph.pipeline.lead_resume_note import lead_resume_note, tool_call_sent_as_text
from ralph.process.child_liveness import ChildLivenessRegistry
from ralph.process.liveness import DefaultLivenessProbe
from ralph.recovery.agent_failure_ledger import Cooldown
from ralph.recovery.attempt_facts import TerminationIssuer
from ralph.recovery.attempt_outcome import AttemptOutcome
from ralph.recovery.attempt_outcome_kind import AttemptOutcomeKind
from tests.fake_handle import _FakeHandle
from tests.recovery.test_cooldown_real_invocation_main_phases import _MainPhaseHarness
from tests.recovery.test_development_analysis_consecutive_limit import _run_step

if TYPE_CHECKING:
    from collections.abc import Iterator
    from contextlib import AbstractContextManager
    from pathlib import Path

    from ralph.pipeline.agent_retry_intent import AgentRetryIntent

_SESSION = "ses_lead"
_SEP = "]<]minimax[>["
_CALL = (
    f'{_SEP}<invoke name="bash">{_SEP}<command>sleep 115; git status{_SEP}</command>'
    f"{_SEP}<timeout_ms>119000{_SEP}</timeout>{_SEP}</invoke>"
)


def _no_signals(*_args: object, **_kwargs: object) -> CompletionSignals:
    return CompletionSignals(False, False, ())


@pytest.mark.parametrize(
    ("artifact_type", "ending"),
    [
        ("development_result", nullcontext()),
        ("plan", pytest.raises(OpenCodeResumableExitError)),
    ],
)
def test_children_that_ended_with_their_lead_are_not_waited_for(
    tmp_path: Path, artifact_type: str, ending: AbstractContextManager[object]
) -> None:
    clock = FakeClock()
    registry = ChildLivenessRegistry(
        progress_ttl=45.0,
        heartbeat_ttl=15.0,
        stale_label_ttl=10.0,
        exit_reconcile=5.0,
        now=clock.monotonic,
    )
    strategy = OpenCodeExecutionStrategy(label_scope="run-1", registry=registry)
    for child in ("ses_child_1", "ses_child_2"):
        strategy.record_native_child_progress(child)
    recorder = TerminationRecorder()
    began = clock.monotonic()

    with ending:
        check_process_result(
            _FakeHandle(has_descendants=False),
            "opencode",
            [],
            CompletionCheckOptions(
                execution_strategy=strategy,
                liveness_probe=DefaultLivenessProbe(registry=registry),
                workspace_path=tmp_path,
                required_artifact=RequiredArtifact(
                    phase="development",
                    artifact_type=artifact_type,
                    artifact_path=f".agent/artifacts/{artifact_type}.md",
                    markdown_path=None,
                    normalizer=None,
                ),
                policy=TimeoutPolicy(
                    idle_timeout_seconds=None,
                    parent_exit_grace_seconds=1.0,
                    descendant_wait_timeout_seconds=30.0,
                    descendant_wait_poll_seconds=0.5,
                ),
                evaluate_completion_fn=_no_signals,
            ),
            _clock=clock,
            termination_recorder=recorder,
        )

    assert clock.monotonic() - began < 5.0
    termination = recorder.facts().termination
    assert termination is None or termination.issuer is not TerminationIssuer.POST_EXIT_WATCHDOG


def _intent(
    kind: AttemptOutcomeKind,
    issuer: TerminationIssuer | None = None,
    *,
    resumed: str | None = None,
    returncode: int = 0,
) -> AgentRetryIntent:
    intent = resolve_retry_intent(
        AttemptOutcome(kind=kind, issuer=issuer, verdict=None, reason="ended"),
        phase="development",
        agent="opencode",
        session_id=resumed,
        inactivity_error_type=AgentInactivityTimeoutError,
        exc=OpenCodeResumableExitError("opencode", session_id=_SESSION, returncode=returncode),
        resumed_session_id=resumed,
    )
    assert intent is not None
    return intent


_CLEAN_ENDS = [
    (AttemptOutcomeKind.UNKNOWN, None),
    (AttemptOutcomeKind.TASK_OR_ENVIRONMENT_FAILURE, None),
    (AttemptOutcomeKind.RETRYABLE_FAILURE, None),
    (AttemptOutcomeKind.RUNTIME_ENDED, TerminationIssuer.POST_EXIT_WATCHDOG),
]


@pytest.mark.parametrize(("kind", "issuer"), _CLEAN_ENDS)
def test_a_clean_end_is_resumed_once_and_then_retried_without_exclusion(
    kind: AttemptOutcomeKind, issuer: TerminationIssuer | None
) -> None:
    first = _intent(kind, issuer)
    assert (first.action, first.session_id) == ("resume", _SESSION)

    again = _intent(kind, issuer, resumed=_SESSION)
    assert (again.action, again.session_id) == ("fresh", None)
    assert again.skip_same_agent_retries is False


def test_a_session_that_someone_else_ended_is_not_resumed_as_a_clean_end() -> None:
    stopped = _intent(AttemptOutcomeKind.RUNTIME_ENDED, TerminationIssuer.OPERATOR)
    assert stopped.session_id is None

    crashed = _intent(
        AttemptOutcomeKind.RUNTIME_ENDED, TerminationIssuer.POST_EXIT_WATCHDOG, returncode=1
    )
    assert crashed.session_id is None


def _text(text: str, message: str = "msg_1", session_id: str = _SESSION) -> str:
    part = {"type": "text", "messageID": message, "text": text}
    return json.dumps({"type": "text", "sessionID": session_id, "part": part})


@pytest.mark.parametrize("phase", ["development", "development_analysis"])
def test_the_pipeline_resumes_once_then_starts_afresh_until_the_cooldown(
    phase: str,
    tmp_git_repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path_factory.mktemp("data")))
    harness = _MainPhaseHarness(phase, tmp_git_repo)
    launches: list[tuple[str, str | None, str]] = []

    def invoke_agent(
        _config: AgentConfig, _prompt_file: str, *, options: InvokeOptions
    ) -> Iterator[str]:
        agent = str(options.agent_name)
        launches.append((agent, options.session_id, options.resume_note))

        def stream() -> Iterator[str]:
            session_id = options.session_id or f"ses_{len(launches)}"
            yield _text(_CALL, session_id=session_id)
            if phase != "development":
                raise OpenCodeResumableExitError(agent, session_id=session_id)

        return stream()

    harness.config = UnifiedConfig(
        agents={
            name: AgentConfig(
                cmd="opencode run",
                transport="opencode",
                json_parser="opencode",
                output_flag="--format json",
                session_flag="--session {}",
            )
            for name in harness.agents
        }
    )
    harness.registry = AgentRegistry.from_config(harness.config)
    harness.deps = replace(
        harness.deps,
        invoke_agent=invoke_agent,
        artifact_requirements_resolver=resolve_phase_required_artifact,
    )

    for _step in range(harness.controller.ledger.consecutive_limit + 1):
        _run_step(harness)

    own = [launch for launch in launches if launch[0] == harness.primary]
    assert [session for _agent, session, _note in own][:3] == [None, "ses_1", None]
    assert own[0][2] == ""
    assert "`bash`" in own[1][2]
    assert own[2][2] == ""
    status = harness.controller.agent_eligibility(phase, harness.primary)
    assert isinstance(status, Cooldown)
    assert launches[-1][0] != harness.primary


@pytest.mark.parametrize("writes", [True, False])
def test_a_lead_whose_attempts_changed_the_project_is_resumed_instead_of_cooled_down(
    writes: bool,
    tmp_git_repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path_factory.mktemp("data")))
    harness = _MainPhaseHarness("development", tmp_git_repo)
    launches: list[tuple[str, str | None, str]] = []

    def invoke_agent(
        _config: AgentConfig, _prompt_file: str, *, options: InvokeOptions
    ) -> Iterator[str]:
        launches.append((str(options.agent_name), options.session_id, options.resume_note))
        if writes:
            (tmp_git_repo / f"work_{len(launches)}.txt").write_text("done\n", encoding="utf-8")
        yield _text(_CALL, session_id=options.session_id or f"ses_{len(launches)}")

    opencode = AgentConfig(
        cmd="opencode run",
        transport="opencode",
        json_parser="opencode",
        output_flag="--format json",
        session_flag="--session {}",
    )
    harness.config = UnifiedConfig(agents=dict.fromkeys(harness.agents, opencode))
    harness.registry = AgentRegistry.from_config(harness.config)
    harness.deps = replace(
        harness.deps,
        invoke_agent=invoke_agent,
        artifact_requirements_resolver=resolve_phase_required_artifact,
    )

    for _step in range(harness.controller.ledger.consecutive_limit + 1):
        _run_step(harness)

    agent, session, note = launches[-1]
    if writes:
        assert (agent, session) == (harness.primary, "ses_3")
        assert "`bash`" in note
    else:
        assert agent != harness.primary
        assert session is None


@pytest.mark.parametrize(
    "message",
    [
        _CALL,
        f"I will wait for the workers.\n{_CALL}\n{_SEP}</tool_call>",
        '<invoke name="bash">\n<parameter name="command">ls</parameter>\n</invoke>',
    ],
)
def test_a_message_that_ends_in_a_tool_call_is_recognised(message: str) -> None:
    assert tool_call_sent_as_text([_text(message)]) == "bash"


@pytest.mark.parametrize(
    "lines",
    [
        [],
        ["not json"],
        [_text("All done.")],
        [_text(f"The model once wrote:\n{_CALL}\nand then it stopped.")],
        [_text(f"The model once wrote:\n```\n{_CALL}\n```")],
        [_text(f"The model once wrote:\n```\n{_CALL}")],
        [_text(f"The model once wrote `{_CALL}`")],
        [_text(f"The model once wrote {_CALL}")],
        [_text(f"The model once wrote:\n\n    {_CALL}")],
        [_text(f"The model once wrote:\n\n\t{_CALL}")],
        [_text(_CALL), _text("Finished after all.", "msg_2")],
        [_text(_CALL), json.dumps({"type": "tool_use", "part": {"tool": "bash"}})],
    ],
)
def test_quoted_or_superseded_markup_is_not_a_tool_call(lines: list[str]) -> None:
    assert tool_call_sent_as_text(lines) is None


def _store(tmp_path: Path, children: list[tuple[str, list[dict[str, object]]]]) -> Path:
    db_path = tmp_path / "opencode.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute("CREATE TABLE session (id, parent_id, title, time_created)")
        connection.execute("CREATE TABLE message (id, session_id, time_created, data)")
        for number, (title, messages) in enumerate(children):
            connection.execute(
                "INSERT INTO session VALUES (?, ?, ?, ?)", (f"c{number}", _SESSION, title, number)
            )
            for order, data in enumerate(messages):
                connection.execute(
                    "INSERT INTO message VALUES (?, ?, ?, ?)",
                    (f"m{number}-{order}", f"c{number}", order, json.dumps(data)),
                )
    connection.close()
    return db_path


_ABORTED: dict[str, object] = {"role": "assistant", "error": {"name": "MessageAbortedError"}}
_DONE: dict[str, object] = {"role": "assistant", "finish": "stop"}


def test_only_subagents_whose_last_message_was_aborted_are_named(tmp_path: Path) -> None:
    db_path = _store(
        tmp_path,
        [("C1 captions", [_DONE, _ABORTED]), ("V1 gate", [_DONE]), ("C2 hud", [_ABORTED, _DONE])],
    )

    assert aborted_subagent_titles(db_path, _SESSION) == ("C1 captions",)
    assert aborted_subagent_titles(db_path, "ses_other") == ()
    assert aborted_subagent_titles(tmp_path / "absent.db", _SESSION) == ()


def test_the_note_says_the_call_never_ran_and_names_the_aborted_subagents() -> None:
    note = lead_resume_note([_text(_CALL)], ("C1\ncaptions `x`", "V1 gate"))

    assert "`bash`" in note
    assert "sent as text" in note
    assert "never ran" in note
    assert '"C1 captions \'x\'", "V1 gate"' in note
    assert lead_resume_note([_text("All done.")], ()) == ""


def test_the_note_says_how_to_wait_only_when_subagents_were_aborted() -> None:
    way_to_wait = "Ending your turn aborts every `background` task"

    note = lead_resume_note([_text("Waiting.")], ("U-1 labels",))
    assert way_to_wait in note
    assert "Check what they left behind before you redo their work." in note
    assert way_to_wait not in lead_resume_note([_text(_CALL)], ())


def test_the_note_opens_only_a_resumed_opencode_prompt(tmp_path: Path) -> None:
    prompt_file = tmp_path / "PROMPT.md"
    prompt_file.write_text("Do the task.", encoding="utf-8")
    config = AgentConfig(
        cmd="opencode", transport=AgentTransport.OPENCODE, session_flag="--session {}"
    )

    resumed, fresh = (
        build_command(
            config,
            str(prompt_file),
            options=BuildCommandOptions(
                session_id=session_id, workspace_path=tmp_path, resume_note="It never ran."
            ),
        )[-1]
        for session_id in (_SESSION, None)
    )

    assert resumed.count("This session was reopened") == 1
    assert resumed.index("It never ran.") < resumed.index("Do the task.")
    assert fresh == "Do the task."
