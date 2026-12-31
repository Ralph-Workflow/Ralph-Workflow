from __future__ import annotations

import json
import logging
from importlib.resources import files
from typing import TYPE_CHECKING

import pytest

from ralph.config.mcp_models import McpConfig
from ralph.mcp.tools import JobResult, handle_exec_wait
from ralph.mcp.tools.bridge import tool_specs
from ralph.mcp.tools.coordination import ToolContent
from ralph.process.manager import default_liveness_config
from ralph.prompts.master_prompt import exec_job_guidance_text
from ralph.timeout_defaults import EXEC_JOB_CEILING_MAX_S
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot
from tests.test_exec_jobs import FakeSamplerProc, _TestEnv

if TYPE_CHECKING:
    from pathlib import Path

_CAPABILITY = "ProcessExecBounded"
_QUIET_COMMAND = (
    "A command that may print nothing for 900 s, for example because its output goes through "
    "tail, may be stopped then: let it print its progress, or give it max_runtime_ms 3600000 or more"
)
_HARD_MAXIMUM_MS = int(EXEC_JOB_CEILING_MAX_S * 1000)


class _Job:
    def __init__(self, root: Path, max_runtime_ms: int | None) -> None:
        self.env = _TestEnv(liveness_config=default_liveness_config())
        self.root = root
        self.job_id = self.env.registry.start(
            ["work"], max_runtime_ms=max_runtime_ms, capability=_CAPABILITY
        )

    def reply(self, **params: object) -> str:
        waited = handle_exec_wait(
            MockSession({_CAPABILITY}),
            MockWorkspaceRoot(self.root),
            {"job_id": self.job_id, "wait_ms": 1, **params},
            registry=self.env.registry,
        )
        content = waited.content[0]
        assert isinstance(content, ToolContent)
        return content.text

    def state(self, **params: object) -> dict[str, object]:
        payload = json.loads(self.reply(**params))
        assert isinstance(payload, dict)
        return payload

    def prints(self) -> None:
        self.env.registry.note_output(self.job_id, capability=_CAPABILITY)

    def runs_for(self, seconds: float) -> None:
        self.env.clock.advance(seconds)

    def is_sampled(self) -> None:
        self.env.registry.step_job(self.job_id)


class _SilentJob(_Job):
    def works_for(
        self, seconds: int, *, cpu: float = 0.0, kib_per_s: int = 0, polled: bool = True
    ) -> bool:
        (process,) = self.env.sampler_procs.values()
        for elapsed in range(5, seconds + 1, 5):
            self.runs_for(5)
            process.user_cpu += 5 * cpu
            process.write_bytes += 5 * 1024 * kib_per_s
            self.is_sampled()
            if polled and elapsed % 40 == 0:
                self.env.registry.wait(self.job_id, wait_ms=0, capability=_CAPABILITY)
        return self.env.registry.is_running(self.job_id)


@pytest.mark.parametrize(("declared", "left"), [(600_000, 500), (None, 3500)])
def test_every_reply_names_the_time_left(tmp_path: Path, declared: int | None, left: int) -> None:
    job = _Job(tmp_path, declared)
    job.runs_for(100)

    state = job.state()

    assert state["remaining_s"] == left
    assert "limit_warning" not in state
    assert "limit_change" not in state


def test_a_job_near_its_limit_warns_and_names_the_extension(tmp_path: Path) -> None:
    job = _Job(tmp_path, 600_000)
    job.runs_for(430)

    warning = str(job.state()["limit_warning"])

    assert "170 s" in warning
    assert "exec_wait with a larger max_runtime_ms" in warning
    assert str(_HARD_MAXIMUM_MS) in warning


def test_a_job_at_the_hard_maximum_is_not_told_to_extend(tmp_path: Path) -> None:
    job = _Job(tmp_path, _HARD_MAXIMUM_MS)
    job.runs_for(EXEC_JOB_CEILING_MAX_S - 60)

    warning = str(job.state()["limit_warning"])

    assert "60 s" in warning
    assert "cannot be extended" in warning
    assert "larger max_runtime_ms" not in warning


def test_a_working_job_is_extended_and_outlives_its_first_limit(tmp_path: Path) -> None:
    job = _Job(tmp_path, 300_000)
    job.runs_for(290)
    job.prints()

    state = job.state(max_runtime_ms=900_000)
    job.runs_for(20)
    job.is_sampled()

    assert state["remaining_s"] == 610
    assert "900 s" in str(state["limit_change"])
    assert job.state()["running"] is True
    job.runs_for(591)
    job.is_sampled()
    assert "was killed" in job.reply()


def test_an_extended_silent_job_runs_on_until_its_new_limit(tmp_path: Path) -> None:
    job = _SilentJob(tmp_path, None)
    assert job.works_for(800, cpu=1.0)
    assert "Extended" in str(job.state(max_runtime_ms=7_200_000)["limit_change"])

    assert job.works_for(6390, cpu=1.0)
    assert not job.works_for(10, cpu=1.0)
    result = job.env.registry.last_finished_result()
    assert result is not None
    assert (result.kill_cause, result.elapsed_s) == ("hard_cap", 7200)


def test_an_extended_silent_job_may_stay_unpolled_like_one_started_with_that_limit(
    tmp_path: Path,
) -> None:
    job = _SilentJob(tmp_path, None)
    assert job.works_for(800, cpu=1.0)
    stated = str(job.state(max_runtime_ms=7_200_000)["unpolled_limit"])

    assert "1020 s without them and without a call end it" in stated
    assert job.works_for(1015, cpu=1.0, polled=False)
    assert not job.works_for(10, cpu=1.0, polled=False)


def test_a_silent_job_without_a_limit_or_an_extension_still_ends_after_900_s(
    tmp_path: Path,
) -> None:
    assert not _SilentJob(tmp_path, None).works_for(1200, cpu=1.0)


@pytest.mark.parametrize(
    ("cpu", "kib_per_s", "extended"),
    [(1.0, 0, True), (0.3, 0, True), (0.0, 1000, True), (0.0, 0, False), (0.01, 2, False)],
)
def test_cpu_and_disk_work_allow_an_extension_and_noise_does_not(
    tmp_path: Path, cpu: float, kib_per_s: int, extended: bool
) -> None:
    job = _SilentJob(tmp_path, 600_000)
    assert job.works_for(400, cpu=cpu, kib_per_s=kib_per_s)

    state = job.state(max_runtime_ms=1_200_000)

    assert str(state["limit_change"]).startswith("Extended") is extended
    assert state["remaining_s"] == (800 if extended else 200)


@pytest.mark.parametrize("step_s", [2, 4])
def test_a_job_of_short_busy_steps_is_extended(tmp_path: Path, step_s: int) -> None:
    job = _Job(tmp_path, 600_000)
    (shell,) = job.env.sampler_procs.values()
    for sample in range(1, 190):
        job.runs_for(2.1)
        step, cpu_s = divmod(sample * 2.1, step_s)
        shell.child_procs = [FakeSamplerProc(pid=shell.pid + 1000 + int(step), user_cpu=cpu_s)]
        job.is_sampled()

    state = job.state(max_runtime_ms=1_200_000)

    assert str(state["limit_change"]).startswith("Extended")


def test_a_loop_that_only_starts_sleeps_is_not_extended(tmp_path: Path) -> None:
    job = _Job(tmp_path, 600_000)
    (shell,) = job.env.sampler_procs.values()
    for elapsed in range(3, 400, 3):
        job.runs_for(3)
        shell.child_procs = [FakeSamplerProc(pid=shell.pid + 1000 + elapsed)]
        job.is_sampled()

    state = job.state(max_runtime_ms=1_200_000)

    assert str(state["limit_change"]).startswith("Not extended")


def test_a_copy_killed_at_its_limit_was_still_working(tmp_path: Path) -> None:
    job = _SilentJob(tmp_path, 300_000)
    assert not job.works_for(300, kib_per_s=1000)

    assert "still working (last CPU or disk work" in job.reply()


def test_an_extension_ends_at_the_hard_maximum(tmp_path: Path) -> None:
    job = _Job(tmp_path, 300_000)
    job.runs_for(100)
    job.prints()

    state = job.state(max_runtime_ms=_HARD_MAXIMUM_MS * 2)

    assert state["remaining_s"] == int(EXEC_JOB_CEILING_MAX_S) - 100
    assert f"{int(EXEC_JOB_CEILING_MAX_S)} s" in str(state["limit_change"])


def test_a_job_without_recent_work_is_not_extended_and_still_ends(tmp_path: Path) -> None:
    job = _Job(tmp_path, 300_000)
    job.prints()
    job.runs_for(290)

    state = job.state(max_runtime_ms=900_000)

    assert state["remaining_s"] == 10
    refusal = str(state["limit_change"])
    assert "Not extended" in refusal
    assert "290 s" in refusal
    job.runs_for(11)
    job.is_sampled()
    assert "was killed" in job.reply(max_runtime_ms=900_000)


@pytest.mark.parametrize("asked", [300_000, 1_000])
def test_a_limit_is_never_shortened(tmp_path: Path, asked: int) -> None:
    job = _Job(tmp_path, 300_000)
    job.prints()

    state = job.state(max_runtime_ms=asked)

    assert state["remaining_s"] == 300
    assert "stays at 300 s" in str(state["limit_change"])


@pytest.mark.parametrize("asked", [None, 0, -1, "soon", True])
def test_a_value_that_is_no_limit_changes_nothing(tmp_path: Path, asked: object) -> None:
    job = _Job(tmp_path, 300_000)
    job.prints()

    state = job.state(max_runtime_ms=asked)

    assert state["remaining_s"] == 300
    assert "limit_change" not in state


def test_an_extension_that_arrives_before_the_kill_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _Job(tmp_path, 300_000)
    job.runs_for(301)
    job.prints()
    said: list[object] = []

    class _ExtendAtTheStop(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "stopped at its limit" in record.getMessage():
                said.append(job.state(max_runtime_ms=900_000)["limit_change"])

    log = logging.getLogger("ralph.mcp.tools._exec_jobs")
    monkeypatch.setattr(log, "handlers", [_ExtendAtTheStop()])
    monkeypatch.setattr(log, "disabled", False)
    monkeypatch.setattr(log, "isEnabledFor", lambda _level: True)
    job.is_sampled()

    assert len(said) == 1
    assert "Extended" in str(said[0])
    assert job.state()["running"] is True


def test_an_extension_that_arrives_after_the_kill_returns_the_result(tmp_path: Path) -> None:
    job = _Job(tmp_path, 300_000)
    job.prints()
    job.runs_for(301)
    job.is_sampled()

    assert "was killed after 301000ms" in job.reply(max_runtime_ms=900_000)


def test_the_end_of_the_session_stops_an_extended_job(tmp_path: Path) -> None:
    job = _Job(tmp_path, 300_000)
    job.prints()
    job.state(max_runtime_ms=900_000)

    job.env.registry.shutdown_all("session_end")

    result = job.env.registry.last_finished_result()
    assert isinstance(result, JobResult)
    assert result.kill_cause == "session_end"


def test_a_job_killed_while_working_is_to_be_restarted_with_a_longer_limit(tmp_path: Path) -> None:
    job = _Job(tmp_path, 300_000)
    job.runs_for(297)
    job.prints()
    job.runs_for(4)
    job.is_sampled()

    text = job.reply()

    assert "was killed after 301000ms" in text
    assert "still working" in text
    assert "last output 4 s before" in text
    assert "not with the same limit" in text
    assert "leave max_runtime_ms out" in text
    assert "It wrote no output" in text


def test_a_job_killed_without_work_is_not_called_working(tmp_path: Path) -> None:
    job = _Job(tmp_path, 300_000)
    job.runs_for(301)
    job.is_sampled()

    text = job.reply()

    assert "still working" not in text
    assert "no output and no CPU or disk work" in text
    assert "If it only needs more time, start it again" in text
    assert "find out why" in text


def test_the_unpolled_text_does_not_make_the_limit_depend_on_polling(tmp_path: Path) -> None:
    stated = str(_Job(tmp_path, 300_000).state()["unpolled_limit"])

    assert stated.startswith("This job is stopped at its limit of 300 s")
    assert "even if it is still working and you call exec_wait" in stated


def _schema_text(tool: str) -> str:
    (spec,) = [spec for spec in tool_specs(McpConfig()) if spec.metadata.definition.name == tool]
    properties = spec.metadata.definition.input_schema["properties"]
    assert isinstance(properties, dict)
    return str(properties["max_runtime_ms"]["description"])


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
def test_the_tools_advise_leaving_the_limit_out_for_long_work(tool: str) -> None:
    text = _schema_text(tool)

    assert text.startswith("Leave this out for builds, tests and renders")
    assert "short limit only for a command that should be quick" in text


def test_exec_wait_offers_the_extension() -> None:
    text = _schema_text("exec_wait")

    assert "counted from the start of the job" in text
    assert str(_HARD_MAXIMUM_MS) in text


def test_the_prompt_advises_leaving_the_limit_out_for_long_work() -> None:
    text = exec_job_guidance_text()

    assert "Leave `max_runtime_ms` out for builds, tests and renders" in text
    assert "remaining_s" in text
    assert _QUIET_COMMAND in text.replace("`", "")


def test_the_shared_tool_rules_name_the_exception_for_quiet_commands() -> None:
    rules = files("ralph.prompts") / "templates" / "shared" / "_mcp_tools.jinja"

    assert _QUIET_COMMAND in rules.read_text(encoding="utf-8")


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
def test_the_tools_name_the_exception_for_quiet_commands(tool: str) -> None:
    assert _QUIET_COMMAND in _schema_text(tool)
