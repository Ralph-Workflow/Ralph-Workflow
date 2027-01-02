from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ralph.cli.commands.run import RunPipelineRequest, run_pipeline
from ralph.display.context import make_display_context
from ralph.pipeline import checkpoint
from ralph.prompts.prompt_digest import record_prompt_digest
from tests.scenarios._run_soak import (
    TARGET,
    WORK_FILE,
    AgentCall,
    Interrupt,
    SoakRun,
    assert_interrupted,
    git,
)

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(40)]

_CHILD = Path(__file__).parents[1] / "project_policy" / "_landing_process.py"
_REVIEW = Interrupt("agent", "development_commit_review")
_PROMPT = "Implement the soak change.\n\nAnd this too.\n"
_BLOCKED = 2
_CONFIG_ERROR = 1


def _stopped_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SoakRun:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    assert_interrupted(soak.run(interrupt_at=_REVIEW))
    (soak.root / "PROMPT.md").write_text(_PROMPT, encoding="utf-8")
    record_prompt_digest(soak.root, _PROMPT)
    return soak


def _landing(root: Path, body: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        (sys.executable, str(_CHILD), str(root), body),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _kill_a_landing(root: Path) -> None:
    process = _landing(root, "kill -9 $PPID; sleep 0.1")
    assert process.wait(timeout=20) < 0
    assert git(root, "stash", "list")


def test_a_resume_continues_with_the_prompt_and_the_ignore_file_of_the_killed_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = _stopped_run(tmp_path, monkeypatch)
    ignore = soak.root / ".gitignore"
    earlier = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
    ignore.write_text(f"{earlier}\nmine.log\n", encoding="utf-8")
    (soak.root / WORK_FILE).write_text("VALUE = 7\n", encoding="utf-8")
    (soak.root / "mine.txt").write_text("mine\n", encoding="utf-8")
    _kill_a_landing(soak.root)

    resumed = soak.resume(cli=True, interrupt_at=_REVIEW)

    assert_interrupted(resumed)
    assert resumed.phases == ("development_commit_review",), resumed.describe()
    assert (soak.root / "PROMPT.md").read_text(encoding="utf-8") == _PROMPT
    assert (soak.root / WORK_FILE).read_text(encoding="utf-8") == "VALUE = 7\n"
    assert (soak.root / "mine.txt").read_text(encoding="utf-8") == "mine\n"
    assert "mine.log" in ignore.read_text(encoding="utf-8")
    assert git(soak.root, "stash", "list") == ""


def test_a_second_start_beside_a_living_landing_starts_no_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    soak = _stopped_run(tmp_path, monkeypatch)
    ready, pipe = tmp_path / "ready", tmp_path / "pipe"
    os.mkfifo(pipe)
    holder = os.open(pipe, os.O_RDWR)
    process = _landing(soak.root, f"touch {ready}; cat {pipe}")
    try:
        deadline = time.monotonic() + 20
        while not ready.exists():
            assert time.monotonic() < deadline
            time.sleep(0.01)
        saved = checkpoint.run_state_path(soak.root).read_bytes()
        stashes = git(soak.root, "stash", "list", "--format=%H")

        second = soak.resume(cli=True)

        assert second.exit_code == _BLOCKED
        assert second.phases == ()
        said = "".join(capsys.readouterr()).replace("\n", " ")
        assert str(process.pid) in said
        assert "--resume" in said
        assert process.poll() is None
        assert checkpoint.run_state_path(soak.root).read_bytes() == saved
        assert git(soak.root, "stash", "list", "--format=%H") == stashes
        assert git(soak.root, "status", "--porcelain") == ""
    finally:
        process.kill()
        os.close(holder)
        process.wait()


def test_a_run_killed_during_a_rebase_keeps_its_saved_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = _stopped_run(tmp_path, monkeypatch)
    (soak.root / "mine.txt").write_text("mine\n", encoding="utf-8")
    for path in ("mine.txt", WORK_FILE, "PROMPT.md"):
        git(soak.root, "add", "--", path)
        git(soak.root, "commit", "-q", "-m", path, "--", path)
    soak.move_target("landed.txt", "landed\n", "landed")
    stopped = subprocess.run(
        ("git", "rebase", "--exec", "false", TARGET),
        cwd=soak.root,
        check=False,
        capture_output=True,
    )
    assert stopped.returncode != 0
    assert (soak.root / "PROMPT.md").read_text(encoding="utf-8") != _PROMPT

    resumed = soak.resume(cli=True, interrupt_at=Interrupt("agent", "planning"))

    assert resumed.phases, resumed.describe()
    assert "planning" not in resumed.phases, resumed.describe()
    assert (soak.root / "PROMPT.md").read_text(encoding="utf-8") == _PROMPT


def test_a_configuration_that_only_works_with_the_saved_work_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = _stopped_run(tmp_path, monkeypatch)
    config = soak.root / ".agent" / "ralph-workflow.toml"
    working = config.read_text(encoding="utf-8")
    config.write_text("[general\n", encoding="utf-8")
    git(soak.root, "add", "-f", "--", ".agent/ralph-workflow.toml")
    git(soak.root, "commit", "-q", "-m", "broken", "--", ".agent/ralph-workflow.toml")
    config.write_text(working, encoding="utf-8")
    _kill_a_landing(soak.root)
    assert config.read_text(encoding="utf-8") == "[general\n"

    resumed = soak.resume(cli=True, interrupt_at=_REVIEW)

    assert_interrupted(resumed)
    assert config.read_text(encoding="utf-8") == working


def test_a_note_from_a_run_killed_in_planning_reaches_development(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prompts: dict[str, str] = {}

    def _read(_soak: SoakRun, call: AgentCall) -> None:
        prompts[call.phase] = call.prompt

    phases = ("planning", "development", "development_commit_review")
    soak = SoakRun(tmp_path, monkeypatch, hooks={(phase, 1): _read for phase in phases})
    soak.seed()
    assert_interrupted(soak.run(interrupt_at=Interrupt("agent", "planning")))
    (soak.root / WORK_FILE).write_text("VALUE = 7\n", encoding="utf-8")
    process = _landing(
        soak.root,
        f"echo 'VALUE = 8' > {WORK_FILE}; git commit -q -m landed -- {WORK_FILE};"
        "kill -9 $PPID; sleep 0.1",
    )
    assert process.wait(timeout=20) < 0
    sha = git(soak.root, "stash", "list", "--format=%H")

    resumed = soak.resume(cli=True, interrupt_at=_REVIEW)

    assert_interrupted(resumed)
    said = "".join(capsys.readouterr()).replace("\n", "")
    assert "Nothing is lost" in said
    assert sha in said
    assert "planning" in prompts, resumed.describe()
    assert f"`{sha}:{WORK_FILE}`" in prompts["development"]
    assert git(soak.root, "for-each-ref", "refs/worktree/ralph-restored-work") != ""


def test_a_start_with_its_own_configuration_file_brings_the_work_back_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = _stopped_run(tmp_path, monkeypatch)
    (soak.root / WORK_FILE).write_text("VALUE = 7\n", encoding="utf-8")
    _kill_a_landing(soak.root)
    own = tmp_path / "own.toml"
    own.write_text("[general\n", encoding="utf-8")
    monkeypatch.chdir(soak.root)

    exit_code = run_pipeline(
        RunPipelineRequest(config_path=own, resume=True), display_context=make_display_context()
    )

    assert exit_code == _CONFIG_ERROR
    assert (soak.root / WORK_FILE).read_text(encoding="utf-8") == "VALUE = 7\n"
    assert git(soak.root, "stash", "list") == ""


def test_work_is_not_put_back_into_the_repository_around_a_run_that_lost_its_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    soak = _stopped_run(tmp_path, monkeypatch)
    assert_interrupted(soak.resume(cli=True, interrupt_at=_REVIEW))
    (soak.root / WORK_FILE).write_text("VALUE = 7\n", encoding="utf-8")
    _kill_a_landing(soak.root)
    (soak.root / ".git").rename(tmp_path / "lost")
    git(tmp_path, "init", "-q")
    before = {path: path.stat().st_mtime_ns for path in soak.root.rglob("*") if path.is_file()}
    monkeypatch.chdir(soak.root)

    exit_code = run_pipeline(
        RunPipelineRequest(resume=True), display_context=make_display_context()
    )

    assert exit_code == _BLOCKED
    assert "belongs to the repository in" in " ".join("".join(capsys.readouterr()).split())
    assert {
        path: path.stat().st_mtime_ns for path in soak.root.rglob("*") if path.is_file()
    } == before
    assert git(tmp_path, "for-each-ref") == ""
