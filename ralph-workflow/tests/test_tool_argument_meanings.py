from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from tests.test_tool_argument_names import received_by

if TYPE_CHECKING:
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_name_with_one_meaning_reaches_the_tool": (
        "grep_files declares include as one pattern or a list, so a single pattern given as "
        "file_pattern arrives as it was sent and the handler takes it, instead of being put "
        "into a list first."
    ),
}

_EDIT = {"path": "a", "edits": [{"oldText": "1", "newText": "2"}]}


@pytest.mark.parametrize(
    "given",
    [
        {"path": "a", "target": "1", "replacement": "2"},
        {"Path": "a", "Target": "1", "Replacement": "2"},
        {"file_path": "a", "old_string": "1", "new_string": "2"},
        {"path": "a", "old_text": "1", "new_text": "2", "edit_type": "replace"},
        {"path": "a", "old_content": "1", "new_content": "2"},
        {"path": "a", "target": "1", "content": "2"},
        {"path": "a", "search": "1", "replace": "2"},
        {"path": "a", "oldText": "1", "edits": [{"newText": "2"}]},
        {"path": "a", "newString": "2", "edits": [{"old_string": "1"}]},
        {"path": "a", "edits": [{"target": "1", "replacement": "2"}]},
    ],
)
def test_one_edit_reaches_the_tool_as_an_edit(tmp_path: Path, given: dict[str, object]) -> None:
    assert received_by(tmp_path, "edit_file", given) == _EDIT


def test_an_edit_without_new_text_keeps_nothing_in_its_place(tmp_path: Path) -> None:
    given: dict[str, object] = {"path": "a", "old_content": "1", "new_content": ""}
    assert received_by(tmp_path, "edit_file", given)["edits"] == [{"oldText": "1", "newText": ""}]


@pytest.mark.parametrize("value", [True, "true"])
def test_replacing_every_match_reaches_the_edit(tmp_path: Path, value: object) -> None:
    edit = {"oldText": "1", "newText": "2", "replaceAll": value}
    beside = {"path": "a", "old_string": "1", "new_string": "2", "replace_all": value}
    assert received_by(tmp_path, "edit_file", {"path": "a", "edits": [edit]})["edits"] == [edit]
    assert received_by(tmp_path, "edit_file", beside)["edits"] == [edit]


def test_an_artifact_draft_takes_one_edit_too(tmp_path: Path) -> None:
    given: dict[str, object] = {"artifact_type": "plan", "old_string": "1", "new_string": "2"}
    assert received_by(tmp_path, "ralph_edit_md_artifact", given) == {
        "artifact_type": "plan",
        "edits": _EDIT["edits"],
    }


@pytest.mark.parametrize(
    ("given", "window"),
    [
        ({"start_line": 15, "line_count": 20}, (15, 34)),
        ({"line_offset": 505, "line_range": 60}, (505, 564)),
        ({"line_start": "235", "num_lines": "110"}, (235, 344)),
        ({"start_line": 5, "total_lines": 1}, (5, 5)),
        ({"line_count": 40}, (1, 40)),
        ({"line_offset": 0, "line_count": 40}, (1, 40)),
        ({"start_line": 1, "stop_line": 60}, (1, 60)),
        ({"line_start": 200, "end": "281"}, (200, "281")),
        ({"line_range": [400, 450]}, (400, 450)),
        ({"line_number": 750, "number_of_lines": 80}, (750, 829)),
    ],
)
def test_a_number_of_lines_becomes_a_line_window(
    tmp_path: Path, given: dict[str, object], window: tuple[object, object]
) -> None:
    received = received_by(tmp_path, "read_file", {"path": "a", **given})
    assert received == {"path": "a", "line_start": window[0], "line_end": window[1]}


@pytest.mark.parametrize(
    ("tool", "given", "meant"),
    [
        ("grep_files", {"file_pattern": "*.py"}, {"include": "*.py"}),
        ("grep_files", {"glob": ["*.py"]}, {"include": ["*.py"]}),
        ("grep_files", {"context": "2"}, {"context_before": 2, "context_after": 2}),
        ("grep_files", {"max_count": 5}, {"limit": 5}),
        ("grep_files", {"root": "src"}, {"path": "src"}),
        ("search_files", {"file_pattern": "*.py"}, {"pattern": "*.py"}),
        ("list_directory", {"directory": "src"}, {"path": "src"}),
        ("read_multiple_files", {"files": ["a", "b"]}, {"paths": ["a", "b"]}),
        ("git_log", {"max_count": 5, "path": "a"}, {"count": 5, "path": "a"}),
        ("git_log", {"revision_range": "a..b"}, {"ref": "a..b"}),
        ("git_log", {"files": ["a", "b"]}, {"path": ["a", "b"]}),
        ("git_diff", {"paths": ["a"], "cached": True}, {"path": ["a"], "staged": True}),
        ("git_diff", {"file_path": "a", "ref": "HEAD"}, {"path": "a", "ref": "HEAD"}),
        ("git_show", {"commit": "x", "path": "a"}, {"ref": "x", "path": "a"}),
        ("git_show", {"Arguments": {"object": "x"}, "ToolName": "git_show"}, {"ref": "x"}),
        ("git_status", {"repo_path": "sub"}, {"cwd": "sub"}),
        ("exec", {"command": "a", "timeout": 60000}, {"command": "a", "timeout_ms": 60000}),
        ("exec", {"command": "a", "timeout": "30000"}, {"command": "a", "timeout_ms": 30000}),
        ("exec_wait", {"job_id": "j", "max_wait_ms": 5}, {"job_id": "j", "wait_ms": 5}),
        ("report_progress", {"status": "a", "message": "b"}, {"status": "a", "note": "b"}),
        ("declare_complete", {"message": "a"}, {"summary": "a"}),
        (
            "ralph_submit_md_artifact",
            {"type": "a", "body": "b"},
            {"artifact_type": "a", "content": "b"},
        ),
    ],
)
def test_a_name_with_one_meaning_reaches_the_tool(
    tmp_path: Path, tool: str, given: dict[str, object], meant: dict[str, object]
) -> None:
    assert received_by(tmp_path, tool, given) == meant


@pytest.mark.parametrize(
    ("tool", "given", "right"),
    [
        ("exec", {"command": "a", "timeout": 60}, "timeout_ms, in milliseconds"),
        ("exec", {"command": "a", "env": {"A": "1"}}, "'NAME=value command'"),
        ("exec", {"command": "git", "arguments": ["git log"]}, "whole command in command"),
        ("read_file", {"path": "a", "offset": 25, "length": 60}, "line_start and line_end"),
        ("read_file", {"path": "a", "offset": 25, "lines": 60}, "line_start and line_end"),
        ("grep_files", {"pattern": "a", "path": "b", "end_line": 5}, "read_file"),
        ("git_diff", {"from_ref": "a", "to_ref": "b"}, "'A..B'"),
        ("git_diff", {"stat": True}, "'--stat'"),
        ("git_log", {"args": ["-n", "5"]}, "count"),
        ("git_show", {"ref": "a", "arguments": ["--stat"]}, "'COMMIT:PATH'"),
        ("git_status", {"path": "a"}, "git_diff with path"),
        ("edit_file", {"path": "a", "edits": [], "item": {}}, "edits"),
        ("edit_file", {"path": "a", "oldText": "1", "edits": [{}, {}]}, "edits"),
        ("ralph_submit_md_artifact", {"artifact_type": "plan", "path": "a"}, "markdown text"),
        ("read_multiple_files", {"paths": ["a"], "line_end": 5}, "items"),
    ],
)
def test_a_refusal_names_the_right_argument_in_one_line(
    tmp_path: Path, tool: str, given: dict[str, object], right: str
) -> None:
    with pytest.raises(InvalidParamsError) as caught:
        received_by(tmp_path, tool, given)
    assert right in str(caught.value)
    assert "\n" not in str(caught.value)


def test_a_refusal_names_other_tools_as_the_client_knows_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RALPH_MCP_TOOL_NAME_PREFIX", "ralph_")
    with pytest.raises(InvalidParamsError, match="use ralph_git_diff with path"):
        received_by(tmp_path, "git_status", {"path": "a"})
    with pytest.raises(InvalidParamsError, match="use ralph_read_file"):
        received_by(tmp_path, "grep_files", {"pattern": "a", "end_line": 5})
