from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.checked_accessors import as_object_list
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.bridge import ToolBridge, build_ralph_tool_registry
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.tool_result import ToolResult
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_line_range_that_something_else_contradicts_is_still_refused": "limit is the most "
    "lines to read, as in the other tools, so neither a larger nor a smaller one contradicts a "
    "line range; test_a_limit_that_repeats_the_line_range_does_not_refuse_the_read and "
    "test_a_limit_smaller_than_the_range_says_where_it_goes_on check what is read instead",
    "test_a_refused_combination_names_the_calls_that_work": "a limit smaller than the line range "
    "is read now, so that case moved to "
    "test_a_limit_smaller_than_the_range_says_where_it_goes_on; an offset beside both is refused",
}


def _tools(root: Path) -> ToolBridge:
    session = AgentSession(
        session_id="s", run_id="r", drain="development", capabilities={"WorkspaceRead"}
    )
    return build_ralph_tool_registry(session, FsWorkspace(root))


def _call(root: Path, tool: str, params: dict[str, object]) -> dict[str, object]:
    (root / "a.py").write_text("".join(f"line {number}\n" for number in range(1, 301)))
    result = _tools(root).dispatch(tool, params)
    assert isinstance(result, ToolResult)
    reply: dict[str, object] = json.loads(result.content[0].text)
    return reply


def _read(root: Path, window: dict[str, object]) -> dict[str, object]:
    return _call(root, "read_file", {"path": "a.py", **window})


@pytest.mark.parametrize("beside", [{}, {"offset": 0, "line_end": 0}, {"offset": -1}])
def test_limit_beside_line_start_counts_lines(tmp_path: Path, beside: dict[str, object]) -> None:
    reply = _read(tmp_path, {"line_start": 250, "limit": 40, **beside})

    assert reply["content"] == "".join(f"line {number}\n" for number in range(250, 290))
    assert "lines 250-289 of 300" in str(reply["note"])


@pytest.mark.parametrize("limit", [40, 41, 42, 240, 5000])
@pytest.mark.parametrize("tool", ["read_file", "read_multiple_files"])
def test_a_limit_that_repeats_the_line_range_does_not_refuse_the_read(
    tmp_path: Path, tool: str, limit: int
) -> None:
    window: dict[str, object] = {
        "path": "a.py",
        "line_start": 200,
        "line_end": 240,
        "limit": limit,
    }
    params = window if tool == "read_file" else {"items": [window]}

    reply = _call(tmp_path, tool, params)
    [read] = [reply] if tool == "read_file" else as_object_list(reply["files"])

    assert isinstance(read, dict)
    assert read["content"] == "".join(f"line {number}\n" for number in range(200, 241))
    assert "limit was ignored" in str(read["note"])
    assert "lines 200-240 of 300" in str(read["note"])


@pytest.mark.parametrize(
    "beside", [{"limit": 10, "offset": 5}, {"limit": 42, "offset": 5}, {"head": 41}]
)
def test_a_line_range_that_something_else_contradicts_is_still_refused(
    tmp_path: Path, beside: dict[str, object]
) -> None:
    with pytest.raises(InvalidParamsError) as refused:
        _read(tmp_path, {"line_start": 200, "line_end": 240, **beside})

    assert str(refused.value).startswith("Choose one, for lines 200 to 240: line_start=200")


@pytest.mark.parametrize(
    ("first", "last", "limit", "read_to"),
    [(120, 240, 110, 229), (80, 149, 50, 129), (200, 240, 39, 238), (200, 240, 1, 200)],
)
@pytest.mark.parametrize("tool", ["read_file", "read_multiple_files"])
def test_a_limit_smaller_than_the_range_says_where_it_goes_on(
    tmp_path: Path, tool: str, first: int, last: int, limit: int, read_to: int
) -> None:
    window: dict[str, object] = {
        "path": "a.py",
        "line_start": first,
        "line_end": last,
        "limit": limit,
    }
    params = window if tool == "read_file" else {"items": [window]}

    reply = _call(tmp_path, tool, params)
    [read] = [reply] if tool == "read_file" else as_object_list(reply["files"])

    assert isinstance(read, dict)
    lines = [f"line {number}\n" for number in range(first, read_to + 1)]
    assert str(read["content"]).splitlines() == "".join(lines).splitlines()
    assert f"lines {first}-{read_to} of 300" in str(read["note"])
    assert f"Go on with line_start={read_to + 1}, line_end={last}." in str(read["note"])


def test_a_range_that_ends_with_the_file_has_nothing_to_go_on_with(tmp_path: Path) -> None:
    reply = _read(tmp_path, {"line_start": 290, "line_end": 400, "limit": 50})

    assert "lines 290-300 of 300" in str(reply["note"])
    assert "Go on" not in str(reply["note"])


def test_the_schema_allows_limit_beside_line_start(tmp_path: Path) -> None:
    schema = _tools(tmp_path).get("read_file").metadata.definition.input_schema

    refused = json.dumps(schema["allOf"])

    assert '["line_end", "limit"]' in refused
    assert '["line_start", "limit"]' not in refused


def test_the_reply_names_the_lines_that_exist(tmp_path: Path) -> None:
    assert "lines 290-300 of 300" in str(_read(tmp_path, {"line_start": 290, "limit": 40})["note"])
    assert "has 300 lines" in str(_read(tmp_path, {"line_start": 301, "limit": 40})["note"])


@pytest.mark.parametrize(
    ("window", "content", "note"),
    [
        ({"line_start": 250, "limit": 2}, "line 250\nline 251\n", "lines 250-251 of 300"),
        ({"offset": 7, "limit": 6}, "line 2", "6 bytes from byte 7"),
        ({"limit": 6}, "line 1", "6 bytes from byte 0"),
        ({"head": 1}, "line 1\n", ""),
    ],
)
def test_an_item_reads_the_same_windows(
    tmp_path: Path, window: dict[str, object], content: str, note: str
) -> None:
    item = {"path": "a.py", **window}

    reply = _call(tmp_path, "read_multiple_files", {"items": [item, {"path": "a.py", "tail": 1}]})

    [first, last] = as_object_list(reply["files"])
    assert isinstance(first, dict) and isinstance(last, dict)
    assert first["content"] == content
    assert note in first.get("note", "")
    assert last["content"] == "line 300\n"


def test_an_item_with_a_refused_combination_names_the_calls_and_the_others_are_read(
    tmp_path: Path,
) -> None:
    refused = {"path": "a.py", "line_start": 250, "offset": 5, "limit": 40}

    reply = _call(
        tmp_path, "read_multiple_files", {"items": [refused, {"path": "a.py", "head": 1}]}
    )

    [first, second] = as_object_list(reply["files"])
    assert isinstance(first, dict) and isinstance(second, dict)
    assert "line_start=250, line_end=289" in first["error"]
    assert second["content"] == "line 1\n"
    assert reply["not_read"] == ["a.py"]


@pytest.mark.parametrize(
    ("given", "calls"),
    [
        (
            {"line_start": 250, "offset": 5, "limit": 40},
            ["40 lines from line 250: line_start=250, line_end=289", "offset=5, limit=40"],
        ),
        (
            {"line_start": 200, "line_end": 250, "offset": 5, "limit": 10},
            [
                "line_start=200, line_end=250",
                "10 lines from line 200: line_start=200, line_end=209",
            ],
        ),
        ({"line_end": 289, "limit": 40}, ["line_start=250, line_end=289"]),
        ({"line_start": 250, "offset": 5}, ["line_start=250", "offset=5"]),
        ({"line_start": 250, "head": 40}, ["line_start=250, line_end=289"]),
        ({"line_start": 250, "tail": 40}, ["line_start=250", "tail=40"]),
        ({"offset": 5, "tail": 40}, ["offset=5", "tail=40"]),
        ({"limit": 5, "head": 40}, ["limit=5", "head=40"]),
        ({"head": 5, "tail": 40}, ["head=5", "tail=40"]),
    ],
)
def test_a_refused_combination_names_the_calls_that_work(
    tmp_path: Path, given: dict[str, object], calls: list[str]
) -> None:
    with pytest.raises(InvalidParamsError) as refused:
        _read(tmp_path, given)

    for call in calls:
        assert call in str(refused.value)


@pytest.mark.parametrize(
    ("given", "named", "unusable"),
    [
        (
            {"line_start": 300, "line_end": 250, "limit": 4},
            "line_start=300, line_end=303",
            "line_end=250",
        ),
        (
            {"line_start": 300, "line_end": 250, "limit": 400},
            "line_start=300, line_end=699",
            "line_end=250",
        ),
        ({"line_start": 250, "limit": -5}, "line_start=250", "line_end="),
        ({"line_start": -3, "tail": 4}, "tail=4", "line_start=-3"),
        ({"line_start": -3, "limit": -5}, "with a positive number", "Choose one"),
    ],
)
def test_a_refusal_names_no_call_that_cannot_work(
    tmp_path: Path, given: dict[str, object], named: str, unusable: str
) -> None:
    with pytest.raises(InvalidParamsError) as refused:
        _read(tmp_path, given)

    assert named in str(refused.value)
    assert unusable not in str(refused.value)


@pytest.mark.parametrize(("cap", "cut"), [(30, True), (4000, False)])
def test_the_note_of_an_item_says_when_the_cap_cut_it(tmp_path: Path, cap: int, cut: bool) -> None:
    item = {"path": "a.py", "line_start": 250, "limit": 40}

    reply = _call(tmp_path, "read_multiple_files", {"items": [item], "per_item_max_bytes": cap})

    [read] = as_object_list(reply["files"])
    assert isinstance(read, dict)
    assert (f"Cut by per_item_max_bytes={cap}." in read["note"]) is cut


def test_a_small_window_says_that_it_counted_bytes(tmp_path: Path) -> None:
    reply = _read(tmp_path, {"offset": 250, "limit": 40})

    assert reply["returned_bytes"] == 40
    assert "40 bytes from byte 250" in str(reply["note"])
    assert "40 lines from line 250: line_start=250, line_end=289" in str(reply["note"])


def test_reading_on_in_large_steps_of_bytes_gets_no_note(tmp_path: Path) -> None:
    assert "note" not in _read(tmp_path, {"offset": 250, "limit": 2000})
    assert "note" not in _read(tmp_path, {"line_start": 250, "line_end": 289})
