from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ralph.mcp.tools.workspace import WORKSPACE_EDIT_CAPABILITY, handle_edit_file
from ralph.workspace.fs import FsWorkspace
from tests.mock_session import MockSession

if TYPE_CHECKING:
    from pathlib import Path

_LARGEST_REPLY_AGENTS_RECEIVE_WHOLE = 4_000
_ORIGINAL = "# Notes\n\n- Gates: three pre-existing failures remain\n- Next: tune the economy\n"


def _edit(root: Path, *edits: tuple[str, str]) -> tuple[bool, dict[str, object], str]:
    result = handle_edit_file(
        MockSession(WORKSPACE_EDIT_CAPABILITY),
        FsWorkspace(root),
        {
            "path": "notes.md",
            "edits": [{"oldText": old, "newText": new} for old, new in edits],
        },
    )
    text = result.content[0].text
    return result.is_error, json.loads(text), text


def test_a_near_miss_shows_where_the_file_differs(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text(_ORIGINAL)

    failed, reply, _ = _edit(tmp_path, ("- Gates: three pre-EXISTING failures", "x"))

    assert failed
    assert reply["closest_line"] == 3
    assert str(reply["old_text_continues"]).startswith("EXISTING failures")
    assert str(reply["file_continues"]).startswith("existing failures")


def test_a_later_miss_says_nothing_was_written(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text(_ORIGINAL)

    failed, reply, text = _edit(
        tmp_path, ("tune the economy", "ship it"), ("- Next: tune the armies", "x")
    )

    assert failed
    assert reply["edit_index"] == 1
    assert "No edit was written" in str(reply["message"])
    assert "+- Next: ship it" not in text
    assert (tmp_path / "notes.md").read_text() == _ORIGINAL


def test_a_miss_caused_by_an_earlier_edit_says_so(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text(_ORIGINAL)

    _, reply, _ = _edit(tmp_path, ("tune the economy", "ship it"), ("tune the economy", "x"))

    assert "earlier edit" in str(reply["message"])


def test_text_that_is_nowhere_in_the_file_gets_no_false_lead(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text(_ORIGINAL)

    _, reply, _ = _edit(tmp_path, ("zebra crossing", "x"))

    assert "closest_line" not in reply


def test_a_large_edit_gets_a_reply_that_arrives_whole(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text(_ORIGINAL)
    added = "".join(f"- “row” {index}: {'measured ' * 8}\n" for index in range(200))

    failed, reply, text = _edit(tmp_path, ("- Next: tune the economy\n", added))

    assert not failed
    assert reply["status"] == "applied"
    assert len(text.encode()) <= _LARGEST_REPLY_AGENTS_RECEIVE_WHOLE
    assert "every edit was written" in str(reply["diff"])
    assert (tmp_path / "notes.md").read_text().endswith(added)


def test_a_small_edit_still_returns_its_whole_diff(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text(_ORIGINAL)

    _, reply, _ = _edit(tmp_path, ("tune the economy", "ship it"))

    assert "+- Next: ship it" in str(reply["diff"])
    assert "every edit was written" not in str(reply["diff"])
