from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from loguru import logger

import ralph.cli.commands.commit as commit_cli
from ralph.agents.invoke import (
    AgentInvocationError,
    QuotaExhaustedError,
)
from ralph.agents.registry import AgentRegistry
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline.plumbing.commit_plumbing import run_commit_plumbing
from ralph.pipeline.refusal_words import readable_failure, refusal_words
from ralph.policy.models import AgentsPolicy
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.timeout_seconds(5)

_PLAN_USED_UP = (
    "AI_APICallError: The Token Plan usage limit has been reached. To avoid interruption, please "
    "upgrade your plan or buy credits and turn on auto consumption. (2067)"
)
_TOO_MANY = (
    "AI_APICallError: Token Plan rate limit reached: Upgrade your Token Plan or switch to "
    "pay-as-you-go API usage. (2062)"
)
_SIGN_IN = "Authentication required. Please run 'agent login'"
_OVERLOADED = "overloaded_error: the service is busy"
_NONE_LEFT = "insufficient balance"


def _lines_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refusal: Exception) -> list[str]:
    def _refusing_agent(
        _config: AgentConfig, _prompt_file: str, *, options: object
    ) -> Iterator[str]:
        del options
        raise refusal

    def _no_probe(_config: UnifiedConfig, *, trusted_parent: Path | None = None) -> None:
        del trusted_parent

    monkeypatch.setattr(commit_cli, "invoke_agent", _refusing_agent)
    monkeypatch.setattr(
        "ralph.recovery.dead_agent_probe.production_dead_agent_probe_runner", _no_probe
    )
    agents = {"opencode": AgentConfig(cmd="opencode", transport=AgentTransport.OPENCODE)}
    display_context = make_display_context()
    clock = FakeClock(start=1000.0, wall_time=datetime(2027, 1, 1, 18, 18, tzinfo=UTC))
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", format="{message}")
    try:
        run_commit_plumbing(
            diff="diff --git a/a.py b/a.py\n+x = 1\n",
            repo_root=tmp_path,
            chain_config=commit_cli.CommitChainConfig(
                registry=AgentRegistry.from_config(UnifiedConfig(agents=agents)),
                agents=list(agents),
                verbose=False,
                agents_policy=AgentsPolicy(),
                general_config=UnifiedConfig(general=GeneralConfig(max_same_agent_retries=0)),
            ),
            display_context=display_context,
            pipeline_deps=make_test_pipeline_deps(display_context, recovery_clock=clock),
        )
    finally:
        logger.remove(sink)
    return lines


@pytest.mark.parametrize(
    ("refusal", "words"),
    [
        (QuotaExhaustedError("opencode", _PLAN_USED_UP), _PLAN_USED_UP),
        (QuotaExhaustedError("opencode", _TOO_MANY), _TOO_MANY),
        (
            AgentInvocationError(
                "agent", 1, parsed_output=[json.dumps({"type": "error", "message": _OVERLOADED})]
            ),
            _OVERLOADED,
        ),
        (AgentInvocationError("agent", 1, _SIGN_IN), _SIGN_IN),
    ],
)
def test_the_line_about_the_stopped_agent_names_the_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refusal: Exception,
    words: str,
) -> None:
    lines = _lines_after(tmp_path, monkeypatch, refusal)

    (stopped,) = {line for line in lines if line.startswith("Stopping agent")}
    assert "agent is on cooldown until " in stopped
    assert "; it is retried once the cooldown expires. Reason given: " in stopped
    assert stopped.rstrip("\n").endswith(f" Reason given: {words}")


def test_no_line_shows_a_key_from_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = "sk-" + "made-up-4711-value"
    refusal = QuotaExhaustedError("opencode", f"insufficient balance for {key}")

    lines = _lines_after(tmp_path, monkeypatch, refusal)

    assert any("Reason given: insufficient balance for ***" in line for line in lines)
    assert not any(key in line for line in lines)


@pytest.mark.parametrize(
    "frame",
    [
        {"type": "error", "error": {"name": "APIError", "data": {"message": _NONE_LEFT}}},
        {"type": "result", "is_error": True, "result": _NONE_LEFT},
        {"type": "turn.failed", "error": {"message": _NONE_LEFT}},
        {"type": "message_end", "message": {"stopReason": "error", "errorMessage": _NONE_LEFT}},
        {"event": "error", "message": _NONE_LEFT},
    ],
)
def test_the_last_refusal_in_the_output_of_every_client_is_named(frame: dict[str, object]) -> None:
    earlier = {"type": "error", "message": "an earlier fault"}
    after = {"type": "text", "text": "the provider said: something else"}
    refusal = AgentInvocationError(
        "agent", 1, "noise", parsed_output=[json.dumps(each) for each in (earlier, frame, after)]
    )

    assert refusal_words(refusal) == f" Reason given: {_NONE_LEFT}"


def test_the_words_are_one_short_printable_line() -> None:
    said = "\x1b[31minsufficient balance\r\n\tfor\x07\u202e " + "left " * 99
    frame = json.dumps({"type": "error", "message": said})

    words = refusal_words(AgentInvocationError("agent", 1, parsed_output=[frame]))

    assert words.startswith(" Reason given: insufficient balance for left left")
    assert words.isprintable()
    assert len(words) <= len(" Reason given: ") + 200


@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        (
            "502 <!DOCTYPE html>\n<html><head><style>a{}</style><title>502 Bad &amp; Gateway"
            "</title></head><body>" + "<p>text</p>" * 300 + "</body></html>",
            "502 502 Bad & Gateway",
        ),
        (
            "<html><script>let a = 1;</script><body><h1>Too many</h1> <p>requests</p></body>",
            "Too many requests",
        ),
        (
            '429 {"type": "error", "request_id": "'
            + "r-" * 200
            + '", "error": {"message": "Plan \\"Plus\\" is\\nused up", "extra": ["long"]}}',
            '429 Plan "Plus" is used up',
        ),
        ('{"error": {"message": "cut off in the mid', "cut off in the mid"),
        ('{"error": {"message": "a broken \\u00', "a broken \\u00"),
        ('{"code": 429}', '{"code": 429}'),
    ],
)
def test_a_web_page_or_a_json_answer_is_reduced_to_what_it_says(answer: str, shown: str) -> None:
    assert refusal_words(QuotaExhaustedError("agent", answer)) == f" Reason given: {shown}"


def test_a_long_json_answer_without_a_message_is_cut() -> None:
    words = refusal_words(QuotaExhaustedError("agent", '{"codes": [' + "429, " * 500))

    assert words.startswith(' Reason given: {"codes": [429, 429')
    assert words.endswith("\u2026")
    assert len(words) == len(" Reason given: ") + 200


def test_without_a_reason_the_line_ends_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = _lines_after(tmp_path, monkeypatch, QuotaExhaustedError("opencode"))

    (stopped,) = {line for line in lines if line.startswith("Stopping agent")}
    assert stopped.rstrip("\n").endswith("it is retried once the cooldown expires.")


@pytest.mark.parametrize(
    "said", [{"type": "error", "message": "stream closed"}, {"type": "text", "text": _PLAN_USED_UP}]
)
def test_a_stop_that_is_no_refusal_gets_no_words(said: dict[str, object]) -> None:
    stop = AgentInvocationError("agent", 1, "broken pipe", parsed_output=[json.dumps(said)])

    assert refusal_words(stop) == ""


def test_a_refusal_without_a_text_adds_nothing() -> None:
    assert refusal_words(QuotaExhaustedError("agent", " \n")) == ""


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("see https://a.example/pay?token=abc123def#x1 now", "see https://a.example/pay?*** now"),
        ("at https://me:pass1word@a.example/v1", "at https://***@a.example/v1"),
        ("Authorization: Bearer abc123def456", "Authorization: Bearer ***"),
        ('{"api_key": "abc123def"}', '{"api_key": "***"}'),
        ("password=hunter2222", "password=***"),
        ("key_" + "12345abcdef", "***"),
        ("id " + "0a1b2c3d" * 4, "id ***"),
    ],
)
def test_secrets_are_hidden(text: str, shown: str) -> None:
    assert readable_failure(text) == shown


@pytest.mark.parametrize(
    "text",
    [
        _PLAN_USED_UP,
        _TOO_MANY,
        "max token: 200000, used 120000",
        "claude-opus-4-5-20251101 is overloaded, see https://status.example/incidents",
        "invalid api_key_not_found_error",
    ],
)
def test_ordinary_words_stay_readable(text: str) -> None:
    assert readable_failure(text) == text
