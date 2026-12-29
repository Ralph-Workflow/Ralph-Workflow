from __future__ import annotations

import json
from typing import TYPE_CHECKING

import ralph.cli.commands.commit as commit_cli
from ralph.agents.invoke import AgentInvocationError, InvokeOptions, QuotaExhaustedError
from ralph.agents.registry import AgentRegistry
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig, GeneralConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline.plumbing import commit_plumbing
from ralph.policy.models import AgentsPolicy
from ralph.recovery.failure_classifier import classify_failure
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from _pytest.monkeypatch import MonkeyPatch

_CODEX_SESSION_ID = "01a2bf82-4666-72b2-9f6d-8bcc6e3dac33"
_STALE_PI_SESSION_ID = "01a2bf82-fcad-7241-a967-75653f65f36b"


def test_pi_no_session_found_matching_classifies_as_reset_session() -> None:
    exc = AgentInvocationError(
        "pi",
        1,
        f"No session found matching '{_CODEX_SESSION_ID}'",
    )
    classified = classify_failure(exc, phase="commit", agent="pi")
    assert classified.reset_session is True


def test_commit_failover_does_not_leak_codex_session_id_into_fallback_pi_agent(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    clock = FakeClock(start=0.0)
    codex_cfg = AgentConfig(cmd="codex", output_flag="--json", transport=AgentTransport.CODEX)
    pi_cfg = AgentConfig(cmd="pi", output_flag="--mode json", transport=AgentTransport.PI)
    registry = AgentRegistry.from_config(
        UnifiedConfig(agents={"codex-primary": codex_cfg, "pi-fallback": pi_cfg})
    )
    general_config = UnifiedConfig(general=GeneralConfig(max_same_agent_retries=0))

    observed_calls: list[tuple[str, str | None]] = []

    def fake_invoke_agent(
        config: AgentConfig,
        _prompt_file: str,
        *,
        options: InvokeOptions,
    ) -> Iterator[str]:
        session_id = options.session_id
        observed_calls.append((config.cmd, session_id))

        if config.cmd == "codex":

            def _codex_stream() -> Iterator[str]:
                yield json.dumps({"type": "thread.started", "thread_id": _CODEX_SESSION_ID})
                raise QuotaExhaustedError(
                    "codex",
                    "Reconnecting... 1/5 (exceeded retry limit, last status: 429 Too Many Requests)",
                    returncode=1,
                )

            return _codex_stream()

        def _pi_stream() -> Iterator[str]:
            if session_id is not None:
                raise AgentInvocationError(
                    "pi",
                    1,
                    f"No session found matching '{session_id}'",
                )
            yield json.dumps({"type": "session", "id": "fresh-pi-session"})
            yield json.dumps(
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "fix: isolate commit sessions"}],
                    },
                }
            )

        return _pi_stream()

    monkeypatch.setattr(commit_cli, "invoke_agent", fake_invoke_agent)

    chain_config = commit_cli.CommitChainConfig(
        registry=registry,
        agents=["codex-primary", "pi-fallback"],
        verbose=False,
        agents_policy=AgentsPolicy(),
        general_config=general_config,
    )
    display_context = make_display_context()
    pipeline_deps = make_test_pipeline_deps(
        display_context,
        registry_factory=lambda _config: registry,
        recovery_clock=clock,
    )

    commit_plumbing.run_commit_plumbing(
        diff="diff --git a/a.py b/a.py\n+x = 1\n",
        repo_root=tmp_path,
        chain_config=chain_config,
        display_context=display_context,
        pipeline_deps=pipeline_deps,
    )

    pi_calls = [sid for cmd, sid in observed_calls if cmd == "pi"]
    assert pi_calls, f"expected pi fallback to be invoked; calls={observed_calls}"
    assert pi_calls[0] is None, (
        f"fallback pi agent must not inherit codex session id; got calls={observed_calls}"
    )


def test_commit_stale_pi_session_error_resets_session_before_retry(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    clock = FakeClock(start=0.0)
    pi_cfg = AgentConfig(cmd="pi", output_flag="--mode json", transport=AgentTransport.PI)
    registry = AgentRegistry.from_config(UnifiedConfig(agents={"pi-only": pi_cfg}))
    general_config = UnifiedConfig(general=GeneralConfig(max_same_agent_retries=0))

    observed_session_ids: list[str | None] = []
    call_count = 0

    def fake_invoke_agent(
        _config: AgentConfig,
        _prompt_file: str,
        *,
        options: InvokeOptions,
    ) -> Iterator[str]:
        nonlocal call_count
        call_count += 1
        session_id = options.session_id
        observed_session_ids.append(session_id)

        if call_count == 1:

            def _stale_fail() -> Iterator[str]:
                yield json.dumps({"type": "session", "id": _STALE_PI_SESSION_ID})
                raise AgentInvocationError(
                    "pi",
                    1,
                    f"No session found matching '{_STALE_PI_SESSION_ID}'",
                )

            return _stale_fail()

        def _fresh_fail() -> Iterator[str]:
            raise AgentInvocationError("pi", 1, "transient failure after fresh session")

        return _fresh_fail()

    monkeypatch.setattr(commit_cli, "invoke_agent", fake_invoke_agent)

    chain_config = commit_cli.CommitChainConfig(
        registry=registry,
        agents=["pi-only"],
        verbose=False,
        agents_policy=AgentsPolicy(),
        general_config=general_config,
    )
    display_context = make_display_context()
    pipeline_deps = make_test_pipeline_deps(
        display_context,
        registry_factory=lambda _config: registry,
        recovery_clock=clock,
    )

    commit_plumbing.run_commit_plumbing(
        diff="diff --git a/a.py b/a.py\n+x = 1\n",
        repo_root=tmp_path,
        chain_config=chain_config,
        display_context=display_context,
        pipeline_deps=pipeline_deps,
    )

    assert len(observed_session_ids) >= 2, (
        f"expected retry after stale session; got {observed_session_ids}"
    )
    assert observed_session_ids[1] is None, (
        f"retry after 'No session found matching' must clear session_id; got {observed_session_ids}"
    )
