from __future__ import annotations

import pytest

from ralph.mcp.tools import ExecJobError, JobResult
from ralph.mcp.tools.exec import ExecutionError
from ralph.timeout_defaults import EXEC_MAX_RUNNING_JOBS, EXEC_QUICK_JOB_MAX_S
from tests.test_exec_jobs import _TestEnv

_CAPABILITY = "ProcessExecBounded"


def _busy() -> tuple[_TestEnv, list[str]]:
    env = _TestEnv()
    jobs = [
        env.registry.start(["make", f"gate-{index}"], capability=_CAPABILITY)
        for index in range(EXEC_MAX_RUNNING_JOBS)
    ]
    return env, jobs


@pytest.mark.parametrize(
    "command",
    [
        ["git", "rev-parse", "HEAD"],
        ["git", "rev-list", "--count", "main..HEAD"],
        ["git", "grep", "-n", "x", "--", "src"],
        ["git", "grep", "-nE", "-A3", "--cached", "x"],
        ["git", "ls-files"],
        ["git", "ls-files", "--others", "--exclude-standard"],
        ["head", "-12", "a.log"],
        ["sed", "-n", "105,195p;403,465p", "a.gd"],
        ["sh", "-c", "sed -n '1p;2p' a; git grep -n 'f.*\\|0.25' -- b | tail -22"],
        ["sh", "-c", "rg -n 'a|b' src && wc -l a | sort -n | uniq -c"],
        ["git", "cat-file", "-p", "HEAD:a"],
        ["grep", "-rnE", "--include=*.py", "-B", "2", "x", "src"],
        ["rg", "-n", "-g", "*.py", "--max-count=3", "x"],
        ["sh", "-c", "ls -la --time-style=full-iso a | sort -k2,2n -t ' ' | cut -c1-200"],
        ["sh", "-c", "tail -n +5 a | tr -d x | nl -ba | cat -A"],
    ],
)
def test_a_short_read_runs_while_every_slot_is_taken(command: list[str]) -> None:
    env, _jobs = _busy()
    assert env.registry.is_running(env.registry.start(command, capability=_CAPABILITY))


@pytest.mark.parametrize(
    "command",
    [
        ["make", "test"],
        ["python3", "x.py"],
        ["./head", "a"],
        ["bash", "-c", "head a"],
        ["git", "-c", "alias.show=!make", "show"],
        ["git", "push"],
        ["git", "status"],
        ["git", "grep", "-Omake", "x"],
        ["git", "grep", "-nOmake", "x"],
        ["git", "grep", "--op=make", "x"],
        ["git", "ls-files", "-cm"],
        ["git", "ls-files", "--modified"],
        ["git", "ls-files", "-m"],
        ["git", "cat-file", "-p", ":a"],
        ["git", "rev-parse", "^:a"],
        ["git", "rev-list", "HEAD..:a"],
        ["git", "grep", "--open-files-in-pager=make", "x"],
        ["git", "grep", "--textconv", "x"],
        ["git", "grep", "-e", "--op=make", "x"],
        ["git", "grep", "-e", "--", "-Omake", "x"],
        ["git", "cat-file", "--textc", "HEAD:a"],
        ["git", "cat-file", "--filt", "HEAD:a"],
        ["git", "log"],
        ["git", "log", "-p", "--no-textconv", "--no-ext-diff"],
        ["git", "show", "HEAD"],
        ["git", "rev-parse", "--unknown"],
        ["git", "rev-list", "--format=%G?", "HEAD"],
        ["tail", "-f", "a"],
        ["tail", "-5f", "a"],
        ["tail", "--follow=name", "a"],
        ["grep", "--unknown", "x"],
        ["rg", "-z", "x"],
        ["rg", "-nz", "x"],
        ["rg", "--search-zip", "x"],
        ["rg", "--hostname-bin=make", "x"],
        ["sort", "--out=x", "a"],
        ["sort", "--compress-program=make", "a"],
        ["sort", "--", "-o", "a"],
        ["uniq", "--", "a", "out"],
        ["uniq", "-", "out"],
        ["sed", "-n", "1p", "--in-place", "a"],
        ["rg", "--pre=make", "x"],
        ["rg", "--pre", "make", "x"],
        ["sort", "-o", "out", "a"],
        ["sort", "-no", "out", "a"],
        ["sort", "--comp=make", "a"],
        ["uniq", "a", "out"],
        ["sed", "-i", "s/a/b/", "a"],
        ["sed", "-n", "1e make", "a"],
        ["sh", "-c", "head a; make test"],
        ["sh", "-c", "head a | xargs make"],
        ["sh", "-c", "head $(make test)"],
        ["sh", "-c", "head `make test`"],
        ["sh", "-c", "head a > out"],
        ["sh", "-c", "head a & make"],
        ["sh", "-c", "head a\nmake"],
        ["sh", "-c", "PAGER=make git log"],
        ["sh", "-c", "head 'a"],
        ["sh", "-c", ""],
    ],
)
def test_other_commands_still_need_a_normal_slot(command: list[str]) -> None:
    env, _jobs = _busy()
    with pytest.raises(ExecJobError, match="Running job limit exceeded"):
        env.registry.start(command, capability=_CAPABILITY)


def test_a_search_with_its_own_settings_needs_a_normal_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RIPGREP_CONFIG_PATH", "settings-with-a-preprocessor")
    env, _jobs = _busy()
    with pytest.raises(ExecJobError, match="Running job limit exceeded"):
        env.registry.start(["rg", "x"], capability=_CAPABILITY)


def test_only_one_short_read_runs_beyond_the_limit() -> None:
    env, _jobs = _busy()
    env.registry.start(["head", "a"], capability=_CAPABILITY)
    with pytest.raises(ExecJobError, match=r"read_file.*grep_files"):
        env.registry.start(["tail", "a"], capability=_CAPABILITY)


def test_a_short_read_that_runs_on_is_stopped_whatever_it_asked_for() -> None:
    env, jobs = _busy()
    job_id = env.registry.start(["cat", "fifo"], capability=_CAPABILITY, max_runtime_ms=600_000)
    env.clock.advance(EXEC_QUICK_JOB_MAX_S)
    env.registry.step_job(job_id)
    result = env.registry.wait(job_id, wait_ms=0, capability=_CAPABILITY)
    assert isinstance(result, JobResult)
    assert result.kill_cause == "quick_slot"
    assert all(env.registry.is_running(job) for job in jobs)


def test_a_short_read_keeps_running_when_a_normal_slot_is_free() -> None:
    env, jobs = _busy()
    job_id = env.registry.start(["cat", "fifo"], capability=_CAPABILITY)
    env.registry.cancel(jobs[0], capability=_CAPABILITY)
    env.clock.advance(EXEC_QUICK_JOB_MAX_S)
    env.registry.step_job(job_id)
    assert env.registry.is_running(job_id)
    with pytest.raises(ExecJobError, match="Running job limit exceeded"):
        env.registry.start(["make", "more"], capability=_CAPABILITY)


def test_a_short_read_beyond_the_limit_takes_no_normal_slot() -> None:
    env, jobs = _busy()
    env.registry.start(["head", "a"], capability=_CAPABILITY)
    env.registry.cancel(jobs[0], capability=_CAPABILITY)
    assert env.registry.is_running(env.registry.start(["make", "more"], capability=_CAPABILITY))


def test_the_stop_message_says_why_and_what_to_do() -> None:
    message = str(
        ExecutionError(
            "x", timed_out=True, timeout_cause="quick_slot", job_id="job_1", elapsed_ms=10_000
        )
    )
    assert "extra slot for short reads" in message
    assert "exec_cancel" in message
