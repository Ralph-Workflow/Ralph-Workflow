from __future__ import annotations

from pathlib import Path

from ralph.pipeline.publication_gate import (
    PUBLICATION_GATE_TIMEOUT_SECONDS,
    PublicationGateResult,
    gate_timeout_seconds,
)


def _last_pass(seconds: float) -> PublicationGateResult:
    return PublicationGateResult(
        command="make verify",
        tree_sha="a" * 40,
        exit_code=0,
        timed_out=False,
        output_tail="",
        pass_seconds=seconds,
    )


def test_a_gate_on_a_quiet_host_keeps_ten_times_its_last_pass() -> None:
    assert gate_timeout_seconds(_last_pass(44.4), load_share=0.0) == 444.0


def test_a_gate_on_a_host_three_quarters_busy_gets_four_times_longer() -> None:
    assert gate_timeout_seconds(_last_pass(44.4), load_share=0.75) == 1776.0


def test_contention_never_lifts_the_gate_past_its_hard_ceiling() -> None:
    assert gate_timeout_seconds(_last_pass(120.0), load_share=1.3) == (
        PUBLICATION_GATE_TIMEOUT_SECONDS
    )


def test_the_gate_command_is_given_the_contended_deadline(tmp_path: Path) -> None:
    from ralph.pipeline.publication_gate import PublicationGateRun, check_publication_gate

    seen: list[float] = []

    def runner(command: str, cwd: object, timeout_seconds: float) -> PublicationGateRun:
        del command, cwd
        seen.append(timeout_seconds)
        return PublicationGateRun(exit_code=0, output="ok", elapsed_seconds=10.0)

    policy = tmp_path / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "# Verification policy\n\nRALPH-FACT: authoritative_verify_command: `make verify`\n",
        encoding="utf-8",
    )

    for tree in ("a" * 40, "b" * 40):
        check_publication_gate(
            tmp_path, "HEAD", runner=runner, tree_of=lambda _r, _s, t=tree: t, load_share=0.75
        )

    assert seen[1] == 1200.0
