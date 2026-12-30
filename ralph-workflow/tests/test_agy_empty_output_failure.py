from __future__ import annotations

import re
import types
from pathlib import Path

import pytest

from ralph.agents import _agy_upstream_diagnostic as agy_diag
from ralph.agents.execution_state import strategy_for_transport
from ralph.agents.invoke import AgentInvocationError, CompletionCheckOptions, check_process_result
from ralph.config.enums import AgentTransport
from ralph.recovery import failure_classifier
from ralph.recovery.unavailability_reason import UnavailabilityReason

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_agy_default_cli_log_path_is_the_documented_one": (
        "the default path was the operator's own log, which other AGY runs replace; Ralph no "
        "longer reads it, and the replacement test pins the same path inside the private home"
    ),
    "test_agy_empty_output_regression_names_actionable_upstream_cause": (
        "the login message now says authentication required, the wording Ralph already classifies "
        "as a login problem, so the failure gets that reason and its expiring cooldown"
    ),
}


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ("RESOURCE_EXHAUSTED (code 429)", "quota is exhausted"),
        ("Failed to get OAuth token", "authentication required"),
        ("Failed to resolve model flag: model x is not recognized", "model is unavailable"),
        (
            'jetski: no output produced — a tool required the "command" permission '
            "that headless mode cannot prompt for, so it was auto-denied. "
            "Alternatively, re-run with --dangerously-skip-permissions ...",
            "auto-denied",
        ),
        (
            "Print mode: timed out after 7 polls (printed=3)",
            "print-mode polling timed out",
        ),
    ],
)
def test_agy_empty_output_regression_names_actionable_upstream_cause(
    tmp_path: Path,
    evidence: str,
    expected: str,
) -> None:
    cli_log = tmp_path / "cli.log"
    cli_log.write_text(evidence, encoding="utf-8")
    with pytest.raises(AgentInvocationError, match=expected):
        check_process_result(
            types.SimpleNamespace(returncode=0),
            "agy/gemini-3.6-flash-low",
            [],
            CompletionCheckOptions(
                execution_strategy=strategy_for_transport(AgentTransport.AGY),
                workspace_path=tmp_path,
                agy_cli_log_path=cli_log,
            ),
        )


def _silent_exit(tmp_path: Path, log: str, *, start: int = 0) -> AgentInvocationError:
    cli_log = tmp_path / "cli.log"
    cli_log.write_text(log, encoding="utf-8")
    with pytest.raises(AgentInvocationError) as failure:
        check_process_result(
            types.SimpleNamespace(returncode=0),
            "agy/gemini-3.6-flash-low",
            [""],
            CompletionCheckOptions(
                execution_strategy=strategy_for_transport(AgentTransport.AGY),
                workspace_path=tmp_path,
                agy_cli_log_path=cli_log,
                agy_cli_log_start=start,
            ),
        )
    return failure.value


def test_an_entry_from_before_the_launch_is_not_the_cause(tmp_path: Path) -> None:
    earlier = "RESOURCE_EXHAUSTED (code 429)\n"

    assert "cause unknown" in str(_silent_exit(tmp_path, earlier, start=len(earlier)))
    assert "authentication required" in str(
        _silent_exit(tmp_path, f"{earlier}not logged in\n", start=len(earlier))
    )


@pytest.mark.parametrize(
    "logged",
    [
        "RESOURCE_EXHAUSTED Resets in ya29.FAKE-ACCESS-0001",
        "failed to resolve model flag ya29.FAKE-ACCESS-0001",
        "not logged in: refresh_token=1//FAKE-REFRESH-0002",
    ],
)
def test_the_cause_never_repeats_what_the_log_holds(tmp_path: Path, logged: str) -> None:
    message = str(_silent_exit(tmp_path, logged))

    assert "AGY exited without output because" in message
    assert "FAKE" not in message


def test_a_login_failure_has_its_own_reason_and_tells_the_operator_what_to_do(
    tmp_path: Path,
) -> None:
    error = _silent_exit(tmp_path, "Failed to get OAuth token\n")

    failure = failure_classifier.classify_failure(error, phase="development", agent="agy")

    assert failure.unavailability_reason is UnavailabilityReason.AUTH_CONFIG
    assert "run `agy` in a terminal and sign in" in str(error)


def test_agy_empty_output_regression_without_cause_still_fails(tmp_path: Path) -> None:
    cli_log = tmp_path / "cli.log"
    cli_log.write_text("", encoding="utf-8")
    with pytest.raises(AgentInvocationError, match="completion evidence"):
        check_process_result(
            types.SimpleNamespace(returncode=0),
            "agy/gemini-3.6-flash-low",
            [],
            CompletionCheckOptions(
                execution_strategy=strategy_for_transport(AgentTransport.AGY),
                workspace_path=tmp_path,
                agy_cli_log_path=cli_log,
            ),
        )


@pytest.mark.parametrize(
    ("pattern", "documented_literal"),
    [
        (failure_classifier._SUBSCRIPTION_LIMIT_SUBSTRINGS, "resource_exhausted"),
        (failure_classifier._SUBSCRIPTION_LIMIT_SUBSTRINGS, "quota exhausted"),
        (agy_diag._AUTH_PATTERN, "failed to get OAuth token"),
        (agy_diag._PERMISSION_AUTO_DENY_PATTERN, "auto-denied"),
        (agy_diag._MODEL_PATTERN, "not recognized"),
        (agy_diag._MODEL_PATTERN, "failed to resolve model"),
        (agy_diag._PRINT_MODE_TIMEOUT_PATTERN, r"Print mode: timed out after \d+ polls"),
    ],
)
def test_documented_cli_log_substrings_stay_in_diagnostic_patterns(
    pattern: re.Pattern[str] | tuple[str, ...],
    documented_literal: str,
) -> None:
    searchable = pattern.pattern if isinstance(pattern, re.Pattern) else pattern
    assert documented_literal in searchable


def test_only_the_log_in_a_private_home_is_read() -> None:
    env = {"HOME": "/private"}

    assert agy_diag.private_agy_cli_log_path(env, "http://127.0.0.1:9/mcp") == Path(
        "/private/.gemini/antigravity-cli/cli.log"
    )
    assert agy_diag.private_agy_cli_log_path(env, None) is None


def test_unrecognised_agy_failure_fails_closed_with_useful_diagnostic(
    tmp_path: Path,
) -> None:
    cli_log = tmp_path / "cli.log"
    cli_log.write_text("some brand-new upstream failure mode", encoding="utf-8")

    assert agy_diag.agy_empty_output_reason([], cli_log) is None

    with pytest.raises(AgentInvocationError, match="completion evidence") as excinfo:
        check_process_result(
            types.SimpleNamespace(returncode=0),
            "agy/unknown-model",
            [],
            CompletionCheckOptions(
                execution_strategy=strategy_for_transport(AgentTransport.AGY),
                workspace_path=tmp_path,
                agy_cli_log_path=cli_log,
            ),
        )
    rendered = str(excinfo.value)
    assert "completion sentinel" in rendered
    assert "agy/unknown-model" in rendered
