from __future__ import annotations

from pathlib import Path

from ralph.pipeline.publication_gate import PublicationGateRun, check_publication_gate

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_digest_names_the_gate_step_that_exited_nonzero": (
        "operator decision: time_only is removed because no text clears a red run any more; the "
        "check now asks that the result is neither called too slow nor unproven"
    ),
}

_ERROR_HANDLING_TEST_NOISE_THEN_THE_FAILED_STEP = "\n".join(
    (
        *("Boom error: unexpected failure", "Boom error: expected") * 6,
        "gate bridge-tests took 41.20s (exit 1); contention share 0.30, contention-adjusted 30.1s",
        "gate bridge-tests failed with exit 1: fix the code or the check it runs, never the gate",
        "    Finished `test` profile [unoptimized] target(s) in 0.15s",
        "make: *** [verify] Error 1",
    )
)


class _Gate:
    def __call__(self, command: str, cwd: object, timeout_seconds: float) -> PublicationGateRun:
        del command, cwd, timeout_seconds
        return PublicationGateRun(
            exit_code=1, output=_ERROR_HANDLING_TEST_NOISE_THEN_THE_FAILED_STEP
        )


def _declare(root: Path) -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        "# Verification policy\n\nRALPH-FACT: authoritative_verify_command: `make verify`\n",
        encoding="utf-8",
    )


def test_the_digest_names_the_gate_step_that_exited_nonzero(tmp_path: Path) -> None:
    _declare(tmp_path)

    result = check_publication_gate(
        tmp_path, "HEAD", runner=_Gate(), tree_of=lambda _r, _s: "a" * 40
    )

    assert result is not None
    assert "gate bridge-tests failed with exit 1" in result.failure_digest
    assert "make: *** [verify] Error 1" in result.failure_digest
    assert not result.only_time_failed
    assert not result.unproven
