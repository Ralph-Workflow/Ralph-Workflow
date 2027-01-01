from __future__ import annotations

import io
import json
import threading
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke import (
    AgentInactivityTimeoutError,
    InvokeOptions,
    ResolvedInvocationRuntime,
    invoke_agent,
    resolve_invocation_runtime,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.mcp.protocol.env import MCP_ENDPOINT_ENV
from ralph.process.manager import ProcessManager, ProcessManagerPolicy
from ralph.testing.fake_process import FakePopen, FakePsutil, ProcessState, ProcessStreams

if TYPE_CHECKING:
    from pathlib import Path

_CHILD = "01a2bb95-0e23-7881-abeb-5af3e6dcb4f4"
_FOREIGN = "01a2bb9e-e57b-75c3-8abe-02a066d46d4c"
_FIFTEEN_MINUTES = 900.0
_CODEX = AgentConfig(cmd="codex", transport=AgentTransport.CODEX)


def _item(**item: object) -> str:
    return json.dumps({"type": "item.completed", "item": {"id": "item_1", **item}}) + "\n"


_LINES_BEFORE_THE_SILENCE = (
    _item(
        type="collab_tool_call",
        tool="spawn_agent",
        receiver_thread_ids=[_CHILD],
        agents_states={},
        status="completed",
    ),
    _item(type="agent_message", text="Waiting for the explorer."),
)


class _LeadThatGoesSilent(io.StringIO):
    def __init__(self, ended: threading.Event) -> None:
        super().__init__("".join(_LINES_BEFORE_THE_SILENCE))
        self._ended = ended

    def readline(self, size: int | None = -1, /) -> str:
        line = super().readline(-1 if size is None else size)
        if not line:
            self._ended.wait(5)
        return line

    def __next__(self) -> str:
        line = self.readline()
        if not line:
            raise StopIteration
        return line


class _ClockThatEndsTheLead(FakeClock):
    def __init__(self, ended: threading.Event) -> None:
        super().__init__()
        self._ended = ended

    def wait_for_event(self, event: threading.Event, seconds: float) -> bool:
        if self.monotonic() >= _FIFTEEN_MINUTES:
            self._ended.set()
        return super().wait_for_event(event, seconds)


def _silent_run_lasts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, session_of: str) -> float:
    home = tmp_path / "codex-home"
    folder = home / "sessions" / "2026" / "12" / "27"
    folder.mkdir(parents=True)
    (folder / f"rollout-2026-12-27T23-37-17-{session_of}.jsonl").write_text("{}\n")
    prompt = tmp_path / "PROMPT.md"
    prompt.write_text("hello", encoding="utf-8")
    ended = threading.Event()
    process = FakePopen(
        10_000_000,
        state=ProcessState(returncode=None),
        streams=ProcessStreams(stdout=_LeadThatGoesSilent(ended)),
    )
    manager = ProcessManager(
        policy=ProcessManagerPolicy(log_events=False, enable_zombie_reaper=False),
        sync_process_factory=lambda _command, _options: process,
        psutil=FakePsutil(),
    )
    monkeypatch.setattr("ralph.agents.invoke._process_reader.get_process_manager", lambda: manager)
    monkeypatch.setattr(
        "ralph.agents.invoke.resolve_invocation_runtime",
        lambda *_args, **_kwargs: ResolvedInvocationRuntime(codex_home=home),
    )
    clock = _ClockThatEndsTheLead(ended)
    options = InvokeOptions(
        workspace_path=None, idle_timeout_seconds=300.0, idle_poll_interval_seconds=5.0
    )
    try:
        list(invoke_agent(_CODEX, str(prompt), options=options, _clock=clock))
    except AgentInactivityTimeoutError:
        ended.set()
    return clock.monotonic()


def test_a_working_subagent_keeps_a_silent_codex_run_alive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _silent_run_lasts(monkeypatch, tmp_path, session_of=_CHILD) >= _FIFTEEN_MINUTES


def test_a_fresh_session_of_someone_else_does_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lasted = _silent_run_lasts(monkeypatch, tmp_path, session_of=_FOREIGN)

    assert lasted == pytest.approx(300.0, abs=10.0)


def test_the_watched_folder_is_the_one_made_for_this_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "ralph.agents.invoke.prepare_codex_home_with_upstreams",
        lambda *_args, **_kwargs: (str(tmp_path / "own"), ()),
    )
    persons_own = {"CODEX_HOME": str(tmp_path / "person")}

    with_endpoint = resolve_invocation_runtime(
        _CODEX, {**persons_own, str(MCP_ENDPOINT_ENV): "http://localhost:9999"}, tmp_path
    )
    without = resolve_invocation_runtime(_CODEX, persons_own, tmp_path)

    assert with_endpoint.codex_home == tmp_path / "own"
    assert without.codex_home is None
