from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke import AgentInvocationError, InvokeOptions, QuotaExhaustedError
from ralph.agents.registry import AgentRegistry
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.pipeline.lead_resume_note import note_after_request_rate_limit
from ralph.pipeline.previous_agents import how_the_attempt_ended
from ralph.recovery.agent_failure_ledger import Cooldown
from ralph.recovery.unavailability_reason import UnavailabilityReason
from tests.recovery.test_cooldown_real_invocation_main_phases import _MainPhaseHarness
from tests.recovery.test_development_analysis_consecutive_limit import _run_step

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

_PHASE = "development"
_TOKENS_PER_MINUTE = "AI_APICallError: rate limit exceeded(TPM) (1039)"
_REQUESTS_PER_MINUTE = "AI_APICallError: [1302][Rate limit reached for requests][2026123101]"
_PLAN_USED_UP = (
    "AI_APICallError: The Token Plan usage limit has been reached. To avoid interruption, please "
    "upgrade your plan or buy credits and turn on auto consumption. (2067)"
)
_WRONG_KEY = "AI_APICallError: invalid api key (401)"
_CRASH = "segmentation fault"
_OVERLOADED = "AI_APICallError: Service temporarily unavailable due to resource pressure."

type _Launch = tuple[str, str | None, str, float]


def _refused(detail: str) -> QuotaExhaustedError:
    refusal = QuotaExhaustedError("opencode", detail, returncode=-15)
    refusal.facts = replace(
        refusal.facts,
        event_kinds=("output_line",),
        tool_calls=("read_file",),
        liveness_observed=True,
    )
    return refusal


_PLAN_RATE = (
    "AI_APICallError: Token Plan rate limit reached: Upgrade your Token Plan or switch to "
    "pay-as-you-go API usage. (2062)"
)


def _harness(
    root: Path,
    refusals: list[str | None],
    *,
    transport: str = "opencode",
    session: bool = True,
    attempt_seconds: float = 0.0,
    before_the_end: Sequence[str] = (),
) -> tuple[_MainPhaseHarness, list[_Launch]]:
    harness = _MainPhaseHarness(_PHASE, root)
    launches: list[_Launch] = []

    def invoke_agent(
        _config: AgentConfig, _prompt_file: str, *, options: InvokeOptions
    ) -> Iterator[str]:
        number = len(launches)
        launches.append(
            (
                str(options.agent_name),
                options.session_id,
                options.resume_note,
                harness.clock.monotonic(),
            )
        )

        def stream() -> Iterator[str]:
            harness.clock.advance(attempt_seconds)
            if session:
                part = {"type": "text", "messageID": "msg_1", "text": "Working."}
                yield json.dumps({"type": "text", "sessionID": "ses_lead", "part": part})
            yield from before_the_end
            refusal = refusals[number] if number < len(refusals) else None
            if refusal == _CRASH:
                raise AgentInvocationError("opencode", 1, refusal)
            if refusal is not None:
                yield json.dumps({"type": "error", "error": {"data": {"message": refusal}}})
                raise _refused(refusal)

        return stream()

    harness.config = UnifiedConfig(
        agents={
            name: AgentConfig(
                cmd=f"{transport} run",
                transport=transport,
                json_parser="opencode",
                session_flag="--session {}",
            )
            for name in harness.agents
        }
    )
    harness.registry = AgentRegistry.from_config(harness.config)
    harness.deps = replace(harness.deps, invoke_agent=invoke_agent)
    return harness, launches


@pytest.fixture(autouse=True)
def _own_opencode_store(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path_factory.mktemp("data")))


@pytest.mark.parametrize("refusal", [_TOKENS_PER_MINUTE, _REQUESTS_PER_MINUTE, _PLAN_RATE])
def test_the_lead_goes_on_in_its_session_once_the_cooldown_is_over(
    refusal: str, tmp_git_repo: Path
) -> None:
    harness, launches = _harness(tmp_git_repo, [refusal])

    _run_step(harness)

    assert [(agent, session) for agent, session, _note, _at in launches] == [
        (harness.primary, None),
        (harness.primary, "ses_lead"),
    ]
    assert [at for *_launch, at in launches] == [0.0, 60.0]
    assert "limited the request rate" in launches[1][2]


def test_a_second_refusal_hands_over_and_the_longer_cooldown_expires(tmp_git_repo: Path) -> None:
    harness, launches = _harness(tmp_git_repo, [_TOKENS_PER_MINUTE, _TOKENS_PER_MINUTE])

    _run_step(harness)
    status = harness.controller.agent_eligibility(_PHASE, harness.primary)
    _run_step(harness)

    assert [agent for agent, *_launch in launches] == [
        harness.primary,
        harness.primary,
        harness.agents[1],
    ]
    assert launches[2][1:3] == (None, "")
    assert isinstance(status, Cooldown)
    assert status.reason == "request_rate_limited"
    harness.clock.advance(120.0)
    assert harness.controller.agent_eligibility(_PHASE, harness.primary).is_eligible


@pytest.mark.parametrize("attempt_seconds", [576.0, 1500.0])
def test_a_long_attempt_without_changes_goes_on_once_and_a_second_refusal_hands_over(
    attempt_seconds: float, tmp_git_repo: Path
) -> None:
    refusal = "rate limit exceeded(TPM) (1039)"
    harness, launches = _harness(tmp_git_repo, [refusal, refusal], attempt_seconds=attempt_seconds)

    _run_step(harness)
    status = harness.controller.agent_eligibility(_PHASE, harness.primary)
    refused_at = harness.clock.monotonic()
    _run_step(harness)

    assert [(agent, session, at) for agent, session, _note, at in launches[:2]] == [
        (harness.primary, None, 0.0),
        (harness.primary, "ses_lead", attempt_seconds + 60),
    ]
    assert launches[2][:2] == (harness.agents[1], None)
    assert isinstance(status, Cooldown)
    assert status.until_ms - refused_at * 1000 == (attempt_seconds + 60) * 1000


def test_a_doubled_cooldown_does_not_end_the_session(tmp_git_repo: Path) -> None:
    refusal = "rate limit exceeded(TPM) (1039)"
    harness, launches = _harness(tmp_git_repo, [refusal])
    harness.controller.record_confirmed_unavailability(
        _PHASE, harness.primary, UnavailabilityReason.REQUEST_RATE_LIMITED
    )
    harness.clock.advance(60.0)

    _run_step(harness)

    assert [(agent, session, at) for agent, session, _note, at in launches] == [
        (harness.primary, None, 60.0),
        (harness.primary, "ses_lead", 120.0),
    ]


def test_a_stop_during_the_pause_is_told_to_the_next_agent(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness, launches = _harness(tmp_git_repo, [_TOKENS_PER_MINUTE])

    def stop(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(harness.clock, "sleep", stop)
    with pytest.raises(KeyboardInterrupt):
        _run_step(harness)

    assert len(launches) == 1
    record = json.loads((tmp_git_repo / ".agent" / "tmp" / "previous_agents.json").read_text())
    assert [(entry["agent"], entry["interrupted"]) for entry in record["agents"]] == [
        (harness.primary, True)
    ]


@pytest.mark.parametrize(
    ("refusal", "changes"),
    [
        (_PLAN_USED_UP, {}),
        (f"{_PLAN_USED_UP} {_TOKENS_PER_MINUTE}", {}),
        (_WRONG_KEY, {}),
        (_OVERLOADED, {}),
        (_TOKENS_PER_MINUTE, {"session": False}),
        (_TOKENS_PER_MINUTE, {"transport": "claude"}),
        (f"{_TOKENS_PER_MINUTE} retry-after: 300", {}),
    ],
)
def test_every_other_refusal_hands_over_at_once(
    refusal: str, changes: dict[str, object], tmp_git_repo: Path
) -> None:
    harness, launches = _harness(tmp_git_repo, [refusal], **changes)
    began = harness.clock.monotonic()

    _run_step(harness)

    assert len(launches) == 1
    assert harness.clock.monotonic() == began
    assert isinstance(harness.controller.agent_eligibility(_PHASE, harness.primary), Cooldown)
    _run_step(harness)
    assert launches[1][:2] == (harness.agents[1], None)


@pytest.mark.parametrize("refusal", [_TOKENS_PER_MINUTE, _PLAN_RATE])
def test_a_refused_subagent_alone_does_not_pause_the_lead(refusal: str, tmp_git_repo: Path) -> None:
    failed = {
        "type": "tool_use",
        "sessionID": "ses_lead",
        "part": {
            "type": "tool",
            "tool": "task",
            "state": {
                "status": "error",
                "input": {"description": "Repair part 1"},
                "error": f"Subagent failed (task_id: ses_child): {refusal}",
            },
        },
    }
    harness, launches = _harness(tmp_git_repo, [], before_the_end=[json.dumps(failed)])

    _run_step(harness)

    assert launches[0][3] == harness.clock.monotonic() == 0.0
    assert [session for _agent, session, _note, _at in launches[1:]] in ([], ["ses_lead"])
    status = harness.controller.agent_eligibility(_PHASE, harness.primary)
    assert not isinstance(status, Cooldown) or status.reason != "request_rate_limited"


def test_an_unrelated_failure_after_the_pause_is_not_blamed_on_the_rate_limit(
    tmp_git_repo: Path,
) -> None:
    harness, launches = _harness(tmp_git_repo, [_TOKENS_PER_MINUTE, _CRASH])

    _run_step(harness)

    assert len(launches) == 2
    status = harness.controller.agent_eligibility(_PHASE, harness.primary)
    assert not isinstance(status, Cooldown) or status.reason != "request_rate_limited"


def test_the_note_names_lost_subagents_and_the_shared_limit() -> None:
    note = note_after_request_rate_limit(("Unit T: speed\nrestore", "Unit `S`"))

    assert '"Unit T: speed restore", "Unit \'S\'"' in note
    assert "no longer running" in note
    assert "counts per minute" in note
    assert "only a few subagents at a time" in note
    assert "no longer running" not in note_after_request_rate_limit(())


def test_the_note_names_each_of_eight_lost_subagents() -> None:
    titles = [f"Repair part {number}" for number in range(8)]

    note = note_after_request_rate_limit(titles)

    assert all(f'"{title}"' in note for title in titles)


def test_the_next_agent_is_told_that_the_request_rate_was_limited() -> None:
    refusal = QuotaExhaustedError("opencode", _TOKENS_PER_MINUTE)

    assert "request rate" in how_the_attempt_ended(refusal, "request_rate_limited")
    assert "error" not in how_the_attempt_ended(refusal, "request_rate_limited")
