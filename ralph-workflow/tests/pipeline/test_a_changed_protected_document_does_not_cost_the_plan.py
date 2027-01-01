from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.cli.commands.run import RunPipelineRequest, run_pipeline
from ralph.display.context import make_display_context
from ralph.prompts.prompt_digest import record_prompt_digest
from tests.scenarios._run_soak import AgentCall, SoakRun, git

if TYPE_CHECKING:
    from pathlib import Path

    from tests.scenarios._run_soak_outcome import RunOutcome

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]

_NAMED = "Uncommitted before this run, committed unchanged before planning: "


def _ask_for_cycles(soak: SoakRun, cycles: int) -> None:
    config = soak.root / ".agent" / "ralph-workflow.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "developer_iters = 1", f"developer_iters = {cycles}"
        ),
        encoding="utf-8",
    )


def _assert_planned_and_developed(outcome: RunOutcome, cycles: int) -> None:
    assert outcome.exit_code == 0, outcome.describe()
    assert outcome.phases[:3] == ("development_commit_review", "development_commit", "planning")
    assert outcome.phases.count("planning") == cycles, outcome.describe()
    assert outcome.phases.count("development") == cycles, outcome.describe()
    assert outcome.final_state is not None
    assert outcome.final_state.get_outer_progress("iteration") == cycles


@pytest.mark.parametrize("name", ["PROMPT.md", "AGENTS.md"])
@pytest.mark.parametrize("cycles", [1, 3])
def test_an_edit_from_before_the_run_is_committed_and_named_and_every_cycle_is_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, cycles: int
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    _ask_for_cycles(soak, cycles)
    edited = (soak.root / name).read_text(encoding="utf-8") + "A note of the user.\n"
    (soak.root / name).write_text(edited, encoding="utf-8")

    outcome = soak.run()

    _assert_planned_and_developed(outcome, cycles)
    assert git(soak.root, "show", f"HEAD:{name}") == edited.strip()
    assert sum(f"{_NAMED}{name}" in line for line in outcome.observer.trail) == 1


@pytest.mark.parametrize(("content", "named"), [(None, "AGENTS.md (deleted)"), ("", "AGENTS.md")])
def test_a_document_the_user_deleted_or_emptied_stays_so_and_the_run_plans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str | None, named: str
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    extra = soak.root / "sub" / "AGENTS.md"
    extra.parent.mkdir()
    extra.write_text("# Sub\n", encoding="utf-8")
    git(soak.root, "add", "--", "sub/AGENTS.md")
    git(soak.root, "commit", "-q", "-m", "docs: sub")
    if content is None:
        extra.unlink()
    else:
        extra.write_text(content, encoding="utf-8")

    outcome = soak.run()

    _assert_planned_and_developed(outcome, 1)
    tracked = git(soak.root, "ls-files", "--", "sub/AGENTS.md")
    assert tracked == ("" if content is None else "sub/AGENTS.md")
    assert extra.exists() is (content is not None)
    assert any(f"{_NAMED}sub/{named}" in line for line in outcome.observer.trail)


def test_an_agent_that_deletes_the_document_is_refused_and_it_comes_back_as_the_user_left_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def delete(soak: SoakRun, _call: AgentCall) -> bool:
        (soak.root / "AGENTS.md").unlink()
        return False

    soak = SoakRun(tmp_path, monkeypatch, hooks={("development", 1): delete})
    soak.seed()
    agents = soak.root / "AGENTS.md"
    edited = agents.read_text(encoding="utf-8") + "A note of the user.\n"
    agents.write_text(edited, encoding="utf-8")

    outcome = soak.run()

    assert outcome.exit_code == 0, outcome.describe()
    assert any(
        "hard tripwires triggered: Protected document deleted: 'AGENTS.md'" in line
        for line in outcome.observer.trail
    ), outcome.describe()
    assert outcome.phases.count("development") == 2
    assert agents.read_text(encoding="utf-8") == edited
    assert git(soak.root, "show", "HEAD:AGENTS.md") == edited.strip()


@pytest.mark.parametrize(
    ("content", "said"), [(None, "Required input file not found"), ("", "input file is empty")]
)
def test_a_missing_or_empty_request_is_refused_before_anything_is_committed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    content: str | None,
    said: str,
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    head = git(soak.root, "rev-parse", "HEAD")
    request = soak.root / "PROMPT.md"
    if content is None:
        request.unlink()
    else:
        request.write_text(content, encoding="utf-8")
    monkeypatch.chdir(soak.root)
    monkeypatch.delenv("RALPH_WORKSPACE", raising=False)
    monkeypatch.setenv("RALPH_DISABLE_TELEMETRY", "1")

    exit_code = run_pipeline(RunPipelineRequest(), display_context=make_display_context())

    captured = capsys.readouterr()
    assert exit_code != 0
    assert said in " ".join((captured.out + captured.err).split())
    assert git(soak.root, "rev-parse", "HEAD") == head


@pytest.mark.parametrize("name", ["PROMPT.md", "AGENTS.md"])
def test_a_finished_run_that_only_commits_an_edit_says_that_nothing_was_planned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    assert soak.run().exit_code == 0
    with (soak.root / name).open("a", encoding="utf-8") as document:
        document.write("A note of the user.\n")

    outcome = soak.resume()

    assert outcome.exit_code == 0, outcome.describe()
    assert outcome.phases == ("development_final_commit_review", "development_final_commit")
    report = soak.root / ".agent" / "artifacts" / "run_time_report.md"
    ending = report.read_text(encoding="utf-8").partition("## Ending\n")[2].partition("\n\n")[0]
    assert "Pipeline completed successfully." not in ending
    assert (
        "Nothing was planned: this run was already complete, and `--resume` only commits and "
        "publishes what is left."
    ) in ending
    assert "Cycles done: 1 of 1." in ending
    assert "To go on, run `ralph`. It plans new cycles from PROMPT.md." in ending


def test_resuming_an_interrupted_run_does_not_say_that_nothing_was_planned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(_soak: SoakRun, _call: AgentCall) -> bool:
        raise KeyboardInterrupt

    soak = SoakRun(tmp_path, monkeypatch, hooks={("planning", 1): interrupt})
    soak.seed()
    soak.run()
    soak.hooks.clear()

    outcome = soak.resume()

    assert outcome.exit_code == 0, outcome.describe()
    assert outcome.phases.count("development") == 1
    report = soak.root / ".agent" / "artifacts" / "run_time_report.md"
    assert "Nothing was planned" not in report.read_text(encoding="utf-8")


def test_resuming_a_finished_run_with_a_new_request_plans_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    assert soak.run().exit_code == 0
    record_prompt_digest(soak.root, (soak.root / "PROMPT.md").read_text(encoding="utf-8"))
    (soak.root / "PROMPT.md").write_text("Implement another change.\n", encoding="utf-8")

    outcome = soak.resume(cli=True)

    _assert_planned_and_developed(outcome, 1)
