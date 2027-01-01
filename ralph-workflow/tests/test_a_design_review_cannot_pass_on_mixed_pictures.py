from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.artifacts.mixed_capture_sets import mixed_set_diagnostics
from ralph.mcp.multimodal.pictured_project import pictured_project, surely_differ
from ralph.mcp.tools.md_artifact import handle_submit_md_artifact
from ralph.prompts.debug_dump import media_registry_path
from ralph.workspace import FsWorkspace
from tests.test_a_design_review_cannot_pass_on_an_incomplete_set import _session, _text, _verdict
from tests.test_an_unfinished_capture_goes_on_where_it_stopped import _CAPTURE, _PAGE, _Project
from tests.test_pending_merge_commit_recovery import _git

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.artifacts.markdown import Diagnostic

_ONE = "a" * 40 + " 1"
_TWO = "a" * 40 + " 2"
_NEXT_COMMIT = "b" * 40 + " 1"


def _row(number: int, call: str, project: str, **more: str) -> dict[str, str]:
    return {
        "artifact_id": str(number),
        "uri": f"ralph://media/{number}",
        "target": "/shop",
        "picture": f"1440x900 light state{number}",
        "capture_call": call,
        "project": project,
        "from_an_earlier_call": "",
        **more,
    }


def _judge(
    root: Path, *rows: dict[str, str], status: str = "pass", place: str = "after_handles"
) -> list[Diagnostic]:
    registry = json.dumps({"schema_version": 1, "artifacts": list(rows)})
    FsWorkspace(root).write(media_registry_path(), registry)
    verdict: dict[str, object] = {"status": status, place: [row["uri"] for row in rows]}
    return mixed_set_diagnostics(root, verdict, "## Verdict\n\n- [V-1] pass | Fine\n")


def test_only_the_pictures_from_before_the_change_are_to_be_taken_again(tmp_path: Path) -> None:
    [refusal] = _judge(tmp_path, _row(1, "x", _ONE), _row(2, "y", _TWO), _row(3, "y", _TWO))

    assert (refusal.rule_id, refusal.severity) == ("DV014", "error")
    assert "1440x900 light state1 (ralph://media/1)" in refusal.message
    assert "ralph://media/2" not in refusal.message
    assert "ralph://media/3" not in refusal.message
    assert "media_capture with target '/shop'" in refusal.message
    assert "submit 'blocked' and name what is missing" in refusal.message


def test_the_state_before_the_change_is_not_to_be_taken_again(tmp_path: Path) -> None:
    rows = (_row(1, "x", _ONE), _row(2, "y", _TWO))

    [refusal] = _judge(tmp_path, *rows, place="before_handles")

    assert "cannot be taken again: cite the before pictures of one" in refusal.message
    assert "use the new handles" not in refusal.message


@pytest.mark.parametrize("status", ["fail", "blocked"])
def test_any_other_verdict_on_mixed_pictures_is_accepted(tmp_path: Path, status: str) -> None:
    rows = (_row(1, "x", _ONE), _row(2, "y", _TWO))

    assert _judge(tmp_path, *rows, status=status) == []


def test_pictures_of_one_call_or_of_an_unchanged_project_pass(tmp_path: Path) -> None:
    assert _judge(tmp_path, _row(1, "x", ""), _row(2, "x", "")) == []
    assert _judge(tmp_path, _row(1, "x", _ONE), _row(2, "y", _ONE)) == []


@pytest.mark.parametrize("earlier", ["", _NEXT_COMMIT])
def test_what_ralph_does_not_know_is_a_note_and_no_refusal(tmp_path: Path, earlier: str) -> None:
    [note] = _judge(tmp_path, _row(1, "x", earlier), _row(2, "y", _ONE))

    assert (note.rule_id, note.severity) == ("DV015", "warning")
    assert "ralph://media/1" in note.message
    assert "ralph://media/2" not in note.message


def test_a_known_change_counts_even_if_the_newest_picture_is_unknown(tmp_path: Path) -> None:
    resumed = _row(1, "x", _ONE, from_an_earlier_call="2027-01-01T03:00:00+00:00")
    rows = (resumed, _row(2, "y", _TWO), _row(3, "z", ""))

    refusal, note = _judge(tmp_path, *rows)

    assert "ralph://media/1" in refusal.message and "ralph://media/3" not in refusal.message
    assert "ralph://media/3" in note.message and "ralph://media/1" not in note.message


def test_a_set_finished_in_two_calls_names_its_older_pictures(tmp_path: Path) -> None:
    resumed = _row(1, "x", _ONE, from_an_earlier_call="2027-01-01T03:00:00+00:00")

    [note] = _judge(tmp_path, resumed, _row(2, "x", _ONE))

    assert note.severity == "warning"
    assert "ralph://media/1" in note.message and "ralph://media/2" not in note.message


def _committed(root: Path, script: str = _CAPTURE) -> _Project:
    project = _Project(root)
    project.workspace.write("capture.sh", script)
    _git(root, "add", "capture.sh", "page.png")
    _git(root, "commit", "--quiet", "-m", "page")
    return project


def _pictures(project: _Project) -> list[str]:
    return [str(row["uri"]) for row in project.capture()[0]["captures"]]


def _pass_on(project: _Project, after: list[str]) -> str:
    verdict = _verdict("pass", after[-1], ", ".join(after))
    return _text(handle_submit_md_artifact(_session(None), project.workspace, verdict))


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_pass_goes_through_once_the_named_pictures_are_taken_again(tmp_git_repo: Path) -> None:
    project = _committed(tmp_git_repo)
    old = _pictures(project)
    (tmp_git_repo / "page.png").write_bytes(_PAGE + b"1")
    new = _pictures(project)

    refused = _pass_on(project, [*old[:2], *new[2:]])

    assert "DV014" in refused
    assert [uri in refused for uri in old] == [True, True, *[False] * 8]
    accepted = json.loads(_pass_on(project, new))
    assert (accepted["valid"], accepted["diagnostics"]) == (True, [])


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_resumed_set_passes_with_a_note_on_its_older_pictures(tmp_git_repo: Path) -> None:
    project = _committed(tmp_git_repo)
    project.fail_at("375 empty")
    project.capture()
    project.fail_at("")
    resumed = _pictures(project)

    accepted = json.loads(_pass_on(project, resumed))

    [note] = accepted["diagnostics"]
    assert (accepted["valid"], note["rule_id"]) == (True, "DV015")
    assert [uri in note["message"] for uri in resumed] == [True, False, *[True] * 8]


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_change_during_the_pictures_is_not_known_and_refuses_nothing(tmp_git_repo: Path) -> None:
    project = _committed(tmp_git_repo, f'echo "$RALPH_CAPTURE_STATE" >> seen\n{_CAPTURE}')
    old, new = _pictures(project), _pictures(project)

    accepted = json.loads(_pass_on(project, [*old[:2], *new[2:]]))

    assert accepted["valid"] is True
    assert {note["rule_id"] for note in accepted["diagnostics"]} == {"DV015"}


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_second_change_counts_in_a_folder_of_a_larger_repository(tmp_git_repo: Path) -> None:
    (tmp_git_repo / "web").mkdir()
    project = _committed(tmp_git_repo / "web")
    page = project.workspace.root / "page.png"
    page.write_bytes(_PAGE + b"1")
    old = _pictures(project)
    page.write_bytes(_PAGE + b"2")
    new = _pictures(project)

    assert "DV014" in _pass_on(project, [*old[:2], *new[2:]])


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_only_changed_contents_count_as_a_change(tmp_git_repo: Path) -> None:
    page = tmp_git_repo / "page.css"
    page.write_text("one", encoding="utf-8")
    _git(tmp_git_repo, "add", "page.css")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "page")
    clean = pictured_project(tmp_git_repo)
    page.write_text("two", encoding="utf-8")
    changed = pictured_project(tmp_git_repo)

    assert surely_differ(clean, changed) is True
    _git(tmp_git_repo, "add", "page.css")
    assert pictured_project(tmp_git_repo) == changed
    page.write_text("one", encoding="utf-8")
    assert pictured_project(tmp_git_repo) == clean
    page.write_text("two", encoding="utf-8")
    _git(tmp_git_repo, "commit", "--quiet", "-am", "next")
    assert surely_differ(changed, pictured_project(tmp_git_repo)) is None
    (tmp_git_repo / "new.css").write_text("x", encoding="utf-8")
    assert surely_differ(pictured_project(tmp_git_repo), changed) is None


def test_a_folder_without_git_gives_no_record(tmp_path: Path) -> None:
    assert pictured_project(tmp_path) == ""
    assert surely_differ("", "") is None
