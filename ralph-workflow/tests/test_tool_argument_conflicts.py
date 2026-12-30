from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.bridge import build_ralph_tool_registry
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.tool_result import ToolResult
from ralph.workspace.fs import FsWorkspace
from tests.test_tool_argument_names import received_by

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("tool", "given", "meant"),
    [
        ("exec", {"command": "a", "cwd": None, "workdir": "b"}, {"command": "a", "cwd": "b"}),
        ("exec", {"command": "a", "cwd": "b", "workdir": None}, {"command": "a", "cwd": "b"}),
        ("exec", {"cmd": None, "CommandLine": "a"}, {"command": "a"}),
        ("git_log", {"count": None, "limit": 5, "n": 5}, {"count": 5}),
        ("git_log", {"limit": 5, "max_count": "5"}, {"count": 5}),
        ("git_show", {"ref": "a", "path": None}, {"ref": "a"}),
        ("read_file", {"path": "a", "file_path": "./a"}, {"path": "a"}),
        (
            "exec",
            {"command": "a", "timeout": 60000, "timeout_ms": 60000},
            {"command": "a", "timeout_ms": 60000},
        ),
        (
            "exec",
            {"command": "a", "timeout": 60000, "timeout_ms": None},
            {"command": "a", "timeout_ms": 60000},
        ),
        (
            "grep_files",
            {"pattern": "a", "context": 2, "context_before": 2},
            {"pattern": "a", "context_before": 2, "context_after": 2},
        ),
        (
            "read_file",
            {"path": "a", "line_start": 5, "line_count": 3, "num_lines": 3, "line_end": 7},
            {"path": "a", "line_start": 5, "line_end": 7},
        ),
    ],
)
def test_null_is_not_given_and_an_equal_value_is_no_conflict(
    tmp_path: Path, tool: str, given: dict[str, object], meant: dict[str, object]
) -> None:
    assert received_by(tmp_path, tool, given) == meant


@pytest.mark.parametrize(
    ("tool", "given", "names"),
    [
        ("exec", {"command": "a", "cwd": "b", "workdir": "c"}, ("cwd", "workdir")),
        ("exec", {"command": "a", "workdir": "b", "Cwd": "c"}, ("workdir", "Cwd")),
        ("exec", {"command": "a", "cmd": "b"}, ("command", "cmd")),
        ("git_show", {"ref": "a", "rev": "b"}, ("ref", "rev")),
        ("git_show", {"rev": "a", "commit": "b"}, ("rev", "commit")),
        ("git_log", {"limit": 5, "n": 6}, ("limit", "n")),
        ("git_diff", {"staged": True, "cached": False}, ("staged", "cached")),
        ("read_file", {"path": "docs/README.md", "file": "README.md"}, ("path", "file")),
        ("exec", {"command": "a", "timeout": 60000, "timeout_ms": 5}, ("timeout", "timeout_ms")),
        (
            "grep_files",
            {"pattern": "a", "context": 2, "context_after": 3},
            ("context", "context_after"),
        ),
        (
            "read_file",
            {"path": "a", "line_start": 5, "line_count": 3, "line_end": 9},
            ("line_count", "line_end"),
        ),
        (
            "read_file",
            {"path": "a", "line_start": 5, "line_range": [6, 9]},
            ("line_range", "line_start"),
        ),
        (
            "read_file",
            {"path": "a", "line_count": 3, "num_lines": 4},
            ("line_count", "num_lines"),
        ),
    ],
)
def test_different_values_for_one_argument_are_refused_with_both_names(
    tmp_path: Path, tool: str, given: dict[str, object], names: tuple[str, str]
) -> None:
    first, second = map(re.escape, names)
    with pytest.raises(
        InvalidParamsError, match=f"^{tool}: {first} and {second} have different values"
    ):
        received_by(tmp_path, tool, given)


def _edit(**more: object) -> dict[str, object]:
    return {"oldText": "a", "newText": "b", **more}


@pytest.mark.parametrize(
    ("given", "edits"),
    [
        ({"edits": [_edit(replaceAll=True)]}, [_edit(replaceAll=True)]),
        ({"edits": [_edit(replaceAll=True)], "replace_all": None}, [_edit(replaceAll=True)]),
        ({"edits": [_edit(replaceAll=True)], "replaceAll": "true"}, [_edit(replaceAll=True)]),
        (
            {"edits": [_edit(replaceAll=None), _edit()], "replaceAll": True},
            [_edit(replaceAll=True), _edit(replaceAll=True)],
        ),
        ({"edits": [_edit()], "old_string": "a"}, [_edit()]),
        ({"old_string": "a", "old_text": "a", "new_text": "b"}, [_edit()]),
    ],
)
def test_a_value_beside_the_edits_is_the_default_for_each(
    tmp_path: Path, given: dict[str, object], edits: list[object]
) -> None:
    assert received_by(tmp_path, "edit_file", {"path": "x", **given}) == {
        "path": "x",
        "edits": edits,
    }


@pytest.mark.parametrize(
    ("given", "names"),
    [
        (
            {"edits": [_edit(replaceAll=True, replace_all=False)]},
            ("edits[0].replaceAll", "edits[0].replace_all"),
        ),
        (
            {"edits": [_edit(), _edit(replaceAll=False)], "replaceAll": True},
            ("replaceAll", "edits[1].replaceAll"),
        ),
        (
            {"old_text": "a", "new_text": "b", "replaceAll": True, "replace_all": False},
            ("replaceAll", "replace_all"),
        ),
        ({"edits": [_edit()], "old_string": "c"}, ("old_string", "edits[0].oldText")),
        ({"old_text": "a", "old_string": "c", "new_text": "b"}, ("old_text", "old_string")),
    ],
)
def test_contradicting_values_of_an_edit_are_refused(
    tmp_path: Path, given: dict[str, object], names: tuple[str, str]
) -> None:
    first, second = map(re.escape, names)
    with pytest.raises(
        InvalidParamsError, match=f"^edit_file: {first} and {second} have different values"
    ):
        received_by(tmp_path, "edit_file", {"path": "x", **given})


def test_two_envelopes_are_not_unwrapped(tmp_path: Path) -> None:
    given: dict[str, object] = {"Arguments": {"ref": "a"}, "arguments": {"ref": "b"}}
    with pytest.raises(InvalidParamsError, match="does not accept: Arguments, arguments"):
        received_by(tmp_path, "git_show", given)


def _read(root: Path, **params: object) -> str:
    session = AgentSession(
        session_id="s", run_id="r", drain="development", capabilities={"WorkspaceRead"}
    )
    registry = build_ralph_tool_registry(session, FsWorkspace(root))
    result = registry.dispatch("read_file", params)
    assert isinstance(result, ToolResult)
    return str(result.content[0].text)


def test_paths_are_compared_as_places_in_the_workspace(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("inner")
    (tmp_path / "a.md").write_text("outer")
    (tmp_path / "link").symlink_to("docs")

    absolute = str(tmp_path / "docs" / "a.md")
    assert "inner" in _read(tmp_path, path=absolute, file_path="docs/a.md")
    assert "inner" in _read(tmp_path, path="link/a.md", file="docs/a.md")
    with pytest.raises(InvalidParamsError, match="path and file have different values"):
        _read(tmp_path, path=absolute, file="a.md")
