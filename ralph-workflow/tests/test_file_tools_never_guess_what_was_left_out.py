from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.bridge import build_ralph_tool_registry
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.tool_result import ToolResult
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

_BEFORE = {"a.txt": "one\ntwo\nthree\n", "b.txt": "other\n", "folder/c.txt": "kept\n"}
_OLD = {"oldText": "one"}
_WHOLE_EDIT = {"oldText": "one", "newText": "1"}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "folder").mkdir()
    for name, text in _BEFORE.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def _call(root: Path, tool: str, params: dict[str, object]) -> ToolResult:
    session = AgentSession(
        session_id="s",
        run_id="r",
        drain="development",
        capabilities={
            "ArtifactSubmit",
            "WorkspaceRead",
            "WorkspaceMetadataRead",
            "WorkspaceEdit",
            "WorkspaceDelete",
            "WorkspaceWriteTracked",
            "WorkspaceWriteEphemeral",
        },
    )
    result = build_ralph_tool_registry(session, FsWorkspace(root)).dispatch(tool, params)
    assert isinstance(result, ToolResult)
    return result


def _refusal(root: Path, tool: str, params: dict[str, object]) -> str:
    with pytest.raises(InvalidParamsError) as refused:
        _call(root, tool, params)
    assert _files(root) == _BEFORE
    return str(refused.value)


def _files(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in root.rglob("*")
        if path.is_file() and ".agent" not in path.parts
    }


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    ("edits", "place", "given"),
    [
        ([_OLD], "edits[0]", "oldText"),
        ([{"oldString": "one"}], "edits[0]", "oldString"),
        ([{"oldText": "one", "newText": None}], "edits[0]", "oldText, newText (null)"),
        ([_WHOLE_EDIT, {"old_str": "two", "reason": "x"}], "edits[1]", "old_str, reason"),
        ([{"newString": "1"}, _WHOLE_EDIT], "edits[0]", "newString"),
    ],
)
def test_an_edit_that_lacks_a_text_changes_nothing_and_names_what_was_given(
    root: Path, edits: list[object], place: str, given: str, dry_run: bool
) -> None:
    message = _refusal(root, "edit_file", {"path": "a.txt", "edits": edits, "dry_run": dry_run})

    lacking = "oldText" if given == "newString" else "newText"
    assert f"{place} lacks {lacking}. Given: {given}." in message
    assert '"edits": [{"oldText": "old", "newText": "new"}]' in message
    assert 'newText "" deletes' in message


@pytest.mark.parametrize("name", ["newText", "newString", "new_str", "new_string", "replacement"])
def test_a_new_text_under_any_accepted_name_replaces_the_old_one(root: Path, name: str) -> None:
    edits = [{"oldText": "one", name: "1"}, {"oldString": "two", "newText": "2"}]

    assert not _call(root, "edit_file", {"filePath": "a.txt", "edits": edits}).is_error

    assert _files(root)["a.txt"] == "1\n2\nthree\n"


def test_an_empty_new_text_deletes(root: Path) -> None:
    edits = [{"oldString": "two\n", "newString": ""}]

    _call(root, "edit_file", {"path": "a.txt", "edits": edits})

    assert _files(root)["a.txt"] == "one\nthree\n"


def test_an_unknown_field_of_an_edit_is_named(root: Path) -> None:
    message = _refusal(
        root, "edit_file", {"path": "a.txt", "edits": [{"oldText": "one", "with": "1"}]}
    )

    assert "edits[0].with" in message


@pytest.mark.parametrize("edits", ["[]", [], ["one"], None])
def test_edits_of_the_wrong_kind_are_answered_with_the_right_form(
    root: Path, edits: object
) -> None:
    message = _refusal(root, "edit_file", {"path": "a.txt", "edits": edits})

    assert '{"oldText": "old", "newText": "new"}' in message


@pytest.mark.parametrize(
    ("tool", "params", "missing", "given"),
    [
        ("edit_file", {"edits": [_WHOLE_EDIT]}, "path", "edits"),
        ("write_file", {"content": "secret-text"}, "path", "content"),
        ("write_file", {"filePath": "a.txt"}, "content", "filePath"),
        ("write_file", {"path": "a.txt", "content": None}, "content", "path, content (null)"),
        ("write_file", {}, "path, content", "nothing"),
        ("append_file", {"path": "a.txt"}, "content", "path"),
        ("move_file", {"src": "a.txt"}, "dest", "src"),
        ("copy_file", {"dest": "b.txt"}, "src", "dest"),
        ("delete_path", {"recursive": True}, "path", "recursive"),
        ("create_directory", {}, "path", "nothing"),
        ("ralph_edit_md_artifact", {"artifact_type": "plan"}, "edits", "artifact_type"),
    ],
)
def test_a_missing_argument_is_answered_with_the_given_names_and_an_example(
    root: Path, tool: str, params: dict[str, object], missing: str, given: str
) -> None:
    message = _refusal(root, tool, params)

    assert f"{tool} lacks {missing}. Given: {given}. Example: {{" in message
    assert "secret-text" not in message


def test_a_draft_edit_that_lacks_its_new_text_is_refused(root: Path) -> None:
    edits = [{"oldText": "one"}]

    message = _refusal(root, "ralph_edit_md_artifact", {"artifact_type": "plan", "edits": edits})

    assert "edits[0] lacks newText. Given: oldText." in message


def test_a_text_that_arrives_as_a_name_is_not_repeated_whole(root: Path) -> None:
    message = _refusal(root, "write_file", {"path": "a.txt", "x" * 500: "y"})

    assert "x" * 100 not in message


@pytest.mark.parametrize("no", [False, "false", "False"])
def test_the_word_false_does_not_overwrite_or_delete(root: Path, no: object) -> None:
    for tool in ("move_file", "copy_file"):
        moved = _call(root, tool, {"src": "a.txt", "dest": "b.txt", "overwrite": no})
        assert moved.is_error
    assert _call(root, "delete_path", {"path": "folder", "recursive": no}).is_error
    assert _files(root) == _BEFORE


def test_the_words_true_and_false_mean_what_they_say(root: Path) -> None:
    edit = {"path": "a.txt", "edits": [_WHOLE_EDIT]}

    _call(root, "edit_file", {**edit, "dry_run": "true"})
    assert _files(root) == _BEFORE
    _call(root, "edit_file", {**edit, "dry_run": "false"})
    assert _files(root)["a.txt"] == "1\ntwo\nthree\n"
    _call(root, "delete_path", {"path": "folder", "recursive": "true"})
    assert "folder/c.txt" not in _files(root)


@pytest.mark.parametrize(
    ("tool", "params", "name"),
    [
        ("move_file", {"src": "a.txt", "dest": "b.txt", "overwrite": "no"}, "overwrite"),
        ("copy_file", {"src": "a.txt", "dest": "b.txt", "overwrite": "maybe"}, "overwrite"),
        ("delete_path", {"path": "folder", "recursive": "no"}, "recursive"),
        ("edit_file", {"path": "a.txt", "edits": [_WHOLE_EDIT], "dry_run": "no"}, "dry_run"),
    ],
)
def test_any_other_word_is_refused(
    root: Path, tool: str, params: dict[str, object], name: str
) -> None:
    assert f"'{name}' must be true or false" in _refusal(root, tool, params)


def test_a_target_that_cannot_be_used_is_not_ignored(root: Path) -> None:
    params = {"path": "a.txt", "edits": [_WHOLE_EDIT], "target": "two"}

    assert "'target' must be an object" in _refusal(root, "edit_file", params)


def test_a_reading_tool_without_a_path_names_what_was_given(root: Path) -> None:
    message = _refusal(root, "stat_path", {"path": None})

    assert "Missing 'path' parameter. Given: nothing. Example: {\"path\": " in message


@pytest.mark.parametrize(
    ("tool", "place"),
    [
        ("edit_file", {"path": "a.txt"}),
        ("ralph_edit_md_artifact", {"artifact_type": "development_result"}),
    ],
)
@pytest.mark.parametrize(("value", "kind"), [(5, "int"), (False, "bool")])
def test_a_protective_hash_that_is_no_text_is_refused(
    root: Path, tool: str, place: dict[str, object], value: object, kind: str
) -> None:
    params = {**place, "edits": [_WHOLE_EDIT], "expected_content_hash": value}

    message = _refusal(root, tool, params)

    assert f"'expected_content_hash' must be a string, not {kind}" in message


def test_a_null_hash_counts_as_not_given(root: Path) -> None:
    _call(
        root,
        "edit_file",
        {"path": "a.txt", "edits": [_WHOLE_EDIT], "expected_content_hash": None},
    )

    assert _files(root)["a.txt"] == "1\ntwo\nthree\n"


@pytest.mark.parametrize("name", ["evidence_id", "span_id", "symbol", "path"])
def test_a_target_selector_that_is_no_text_is_refused(root: Path, name: str) -> None:
    params = {"path": "a.txt", "edits": [_WHOLE_EDIT], "target": {"symbol": "two", name: 5}}

    message = _refusal(root, "edit_file", params)

    assert f"'target.{name}' must be a string, not int" in message


@pytest.mark.parametrize(
    ("tool", "params", "expected"),
    [
        ("write_file", {"path": "a.txt", "content": 98765}, "'content' must be a string, not int"),
        ("write_file", {"path": ["a"], "content": "x"}, "path must be a single value, not list"),
        (
            "edit_file",
            {"path": "a.txt", "edits": [_WHOLE_EDIT], "expected_content_hash": ["ab"]},
            "expected_content_hash must be a single value, not list",
        ),
        ("stat_path", {"path": 98765}, "'path' must be a string, not int"),
    ],
)
def test_a_given_argument_of_the_wrong_type_is_not_called_missing(
    root: Path, tool: str, params: dict[str, object], expected: str
) -> None:
    message = _refusal(root, tool, params)

    assert expected in message
    assert "Missing" not in message
    assert "does not accept" not in message
    assert "98765" not in message


@pytest.mark.parametrize("strategy", ["within_target", "all_in_target"])
def test_a_limit_to_a_target_that_is_not_given_is_refused(root: Path, strategy: str) -> None:
    params = {"path": "a.txt", "edits": [_WHOLE_EDIT], "match_strategy": strategy}

    message = _refusal(root, "edit_file", params)

    assert f"match_strategy '{strategy}' needs a 'target'" in message
    assert "Leave match_strategy out to edit anywhere in the file" in message
