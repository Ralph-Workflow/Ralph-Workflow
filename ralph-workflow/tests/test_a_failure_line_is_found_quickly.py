from __future__ import annotations

import re
from pathlib import Path

import pytest

from ralph.failure_digest import LinePattern, failure_line_digest, without_passing_reports
from ralph.git.secret_content import redact_secrets, secret_labels
from ralph.pipeline.publication_gate import PublicationGateRun, check_publication_gate


@pytest.mark.parametrize(
    "line",
    [
        "[verify] FAILED: lint",
        "--- FAIL: TestCart",
        "ERROR in setup",
        "failed while running: ruff check",
        "3 offenses",
        "src/a.ts:3:4: error",
        "Error TS2322 in cart",
        "Failed with exit code 3",
        "[DEADLINE REACHED]",
        "Deadline Exceeded",
        "deadline exhausted",
        "Budget exhausted",
        "duration guard failed",
        "measured 12 ms at or above 10 ms",
        "[verify] CANCELLED tests",
        "KeyError: 'cart'",
        "CartException: empty",
        "fatal: bad object: cart",
        "panic: runtime: cart",
        "job exited with 7",
        *(f"{cross} cart step" for cross in "\u274c\u2717\u2718\u2716\u2715\u00d7"),
        "lint failed in 3 s",
        "Timeout: cart",
        "cart timed out after 3 s",
        "cart exceeded its 30 s limit",
        "make[2]: *** [cart] Error 2",
        'script "lint" exited with code 2',
        "found a violation",
        "run aborted",
    ],
)
def test_every_kind_of_failure_line_is_still_found(tmp_path: Path, line: str) -> None:
    policy = tmp_path / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `make verify`\n", encoding="utf-8")
    result = check_publication_gate(
        tmp_path,
        "HEAD",
        runner=lambda *_args: PublicationGateRun(exit_code=1, output=f"quiet\n{line}\nquiet\n"),
        tree_of=lambda _root, _commit: "a" * 40,
    )

    assert result is not None
    assert result.failure_digest == line
    assert line in result.failure_excerpt


def test_the_full_pattern_only_runs_on_lines_that_can_match() -> None:
    everything = LinePattern(re.compile(""), ("fail",))

    digest = failure_line_digest(
        ["quiet", "It FAILED", "quiet"], everything, half_lines=5, half_chars=99, line_chars=99
    )

    assert digest == "It FAILED"


@pytest.mark.parametrize(
    "line",
    ["PASS cart", "ok 1 - cart", "\u2713 cart", "cart ... OK", "a.py::test_cart PASSED [ 3%]"],
)
def test_a_passing_report_is_left_out(line: str) -> None:
    assert without_passing_reports(f"before\n{line}\nafter") == ["before", "after"]


@pytest.mark.parametrize(
    "secret",
    [
        *(f"{kind}{'Q7' * 8}" for kind in ("AKIA", "ABIA", "ACCA", "ASIA")),
        *(f"{kind}_{'b' * 36}" for kind in ("ghp", "gho", "ghu", "ghs", "ghr")),
        "github_" + "pat_" + "c" * 82,
        *(f"xox{kind}-1234567890-1234567890abc" for kind in "baprs"),
    ],
)
def test_every_kind_of_token_is_still_redacted(secret: str) -> None:
    assert len(secret_labels(f"push {secret} now")) == 1
    assert secret not in redact_secrets(f"push {secret} now")
