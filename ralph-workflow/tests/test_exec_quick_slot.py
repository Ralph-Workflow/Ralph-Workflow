from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools import ExecJobError, JobResult
from ralph.mcp.tools.exec import ExecutionError
from ralph.timeout_defaults import EXEC_MAX_RUNNING_JOBS, EXEC_QUICK_JOB_MAX_S
from tests.test_exec_jobs import _TestEnv

if TYPE_CHECKING:
    from pathlib import Path

_CAPABILITY = "ProcessExecBounded"

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_other_commands_still_need_a_normal_slot": (
        "git status, log and show only read once their helpers are switched off, so they moved to "
        "the short reads."
    ),
}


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
        ["git", "status"],
        ["git", "log", "--oneline", "-5", "--format=%h %s"],
        ["git", "log", "-p", "--no-textconv", "--no-ext-diff"],
        ["git", "show", "--stat", "HEAD"],
        ["git", "diff", "--name-only", "main...HEAD", "--", "src"],
        ["git", "ls-tree", "-r", "--name-only", "HEAD", "docs"],
        ["date", "-u", "+%H:%M:%S"],
        ["sh", "-c", "cd . && date && git status --porcelain | wc -l && grep -hc '  ok  ' a"],
        ["sh", "-c", "cd src/deep; git show HEAD:a | grep -c 'x$'"],
        ["sh", "-c", "grep -aE '^  (ok|FAIL)|EXIT=' a.log; git show 'HEAD@{1}'"],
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
        ["git", "diff", "--output=x"],
        ["git", "diff", "--output", "x"],
        ["git", "show", "--output=x"],
        ["git", "log", "-p", "--output=x"],
        ["git", "diff", "--ext-diff"],
        ["git", "show", "--textconv"],
        ["git", "log", "--show-signature"],
        ["git", "log", "--format=%G?"],
        ["git", "log", "--format=%+G?"],
        ["git", "show", "--format=% G?"],
        ["git", "log", "--pretty=format:%-GS"],
        ["sh", "-c", "cd lin* && ls"],
        ["sh", "-c", "cd lin? && ls"],
        ["sh", "-c", "cd [l]ink && ls"],
        ["git", "status", "-v"],
        ["git", "stash"],
        ["git", "branch", "x"],
        ["date", "-s", "12:00"],
        ["date", "--set=12:00"],
        ["date", "123012002026"],
        ["sh", "-c", "git status; rm a"],
        ["sh", "-c", "git status && git add a"],
        ["sh", "-c", "git diff > out"],
        ["sh", "-c", "git diff >> out"],
        ["sh", "-c", "git show HEAD:a | tee out"],
        ["sh", "-c", "git diff --output=x | head"],
        ["sh", "-c", "for f in a b; do git show HEAD:$f; done"],
        ["sh", "-c", "git diff $NONE--output=x"],
        ["sh", "-c", 'git diff "$NONE--output=x"'],
        ["sh", "-c", 'git diff "\'" $NONE--output=x "\'"'],
        ["sh", "-c", "sort ${NONE}-oout a"],
        ["sh", "-c", "sort {-oout,a}"],
        ["sh", "-c", "git diff *"],
        ["sh", "-c", "git diff ''*"],
        ["sh", "-c", "sort \\\n-oout a"],
        ["sh", "-c", "cat a # '\nrm a\n'"],
        ["sh", "-c", "cd src && rm a"],
        ["sh", "-c", "cd src"],
        ["sh", "-c", "cd .. && git status"],
        ["sh", "-c", "cd / && git status"],
        ["sh", "-c", "cd ~ && git status"],
        ["sh", "-c", "git status && cd src && git status"],
    ],
)
def test_other_commands_still_need_a_normal_slot(command: list[str]) -> None:
    env, _jobs = _busy()
    with pytest.raises(ExecJobError, match="Running job limit exceeded"):
        env.registry.start(command, capability=_CAPABILITY)


@pytest.mark.parametrize(
    ("target", "taken"),
    [
        ("inner", True),
        ("inner/..", True),
        ("inner/../..", False),
        ("src/deep/../..", True),
        ("outer", False),
        ("outer/..", False),
    ],
)
def test_a_cd_through_a_link_must_stay_inside_for_the_shell_and_for_the_real_path(
    tmp_path: Path, target: str, *, taken: bool
) -> None:
    workspace = tmp_path / "workspace"
    (workspace / "src" / "deep").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (workspace / "inner").symlink_to(workspace / "src" / "deep")
    (workspace / "outer").symlink_to(tmp_path / "elsewhere")
    env, _jobs = _busy()
    command = ["sh", "-c", f"cd {target} && ls"]

    if taken:
        job = env.registry.start(command, capability=_CAPABILITY, cwd=str(workspace))
        assert env.registry.is_running(job)
        return
    with pytest.raises(ExecJobError, match="its `cd` leaves the workspace"):
        env.registry.start(command, capability=_CAPABILITY, cwd=str(workspace))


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


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("for f in a b; do cat a; done", "`for` is not on its list of reads"),
        ("cat $FILE", "it uses `$`"),
        ("git diff > out", "it uses a redirect"),
        ("cd .. && git status", "its `cd` leaves the workspace"),
        ("git push", "`git push` is not on its list of reads"),
    ],
)
def test_the_refusal_says_why_the_extra_slot_did_not_take_it(source: str, reason: str) -> None:
    env, _jobs = _busy()
    with pytest.raises(ExecJobError) as refused:
        env.registry.start(["sh", "-c", source], capability=_CAPABILITY)
    assert f"did not take this command: {reason}" in str(refused.value)
    assert "`cd sub/folder && git status --short | head -20`" in str(refused.value)


def test_the_refusal_says_when_the_extra_slot_is_taken() -> None:
    env, _jobs = _busy()
    env.registry.start(["head", "a"], capability=_CAPABILITY)
    with pytest.raises(ExecJobError, match="extra slot for short reads is taken as well"):
        env.registry.start(["git", "status"], capability=_CAPABILITY)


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
