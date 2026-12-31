from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from ralph.mcp.tools.coordination import (
    CapabilityDeniedError,
    InvalidParamsError,
)
from ralph.mcp.tools.workspace import (
    WORKSPACE_READ_CAPABILITY,
    handle_read_multiple_files,
)
from tests.mock_session import MockSession

MEDIA_READ_CAPABILITY = "media.read"
DEFAULT_MAX_INLINE_BYTES = 5_242_880


class TestHandleReadMultipleFiles:
    def test_reads_multiple_files(self) -> None:
        ws = MagicMock()
        ws.read.side_effect = ["content1", "content2"]

        result = handle_read_multiple_files(
            MockSession(WORKSPACE_READ_CAPABILITY),
            ws,
            {"paths": ["file1.txt", "file2.txt"]},
        )
        assert result.is_error is False
        payload = json.loads(result.content[0].text)
        assert len(payload["files"]) == 2
        assert payload["files"][0]["content"] == "content1"
        assert payload["files"][1]["content"] == "content2"

    def test_line_scoped_item_reports_its_real_start_line(self) -> None:
        ws = MagicMock()
        ws.read_lines.return_value = ("content", {})

        result = handle_read_multiple_files(
            MockSession(WORKSPACE_READ_CAPABILITY),
            ws,
            {"items": [{"path": "file.py", "line_start": 20, "line_end": 23}]},
        )

        payload = json.loads(result.content[0].text)
        assert payload["files"][0]["line_start"] == 20

    def test_partial_failure_returns_error_per_file(self) -> None:
        ws = MagicMock()
        ws.read.side_effect = ["content1", FileNotFoundError("not found")]

        result = handle_read_multiple_files(
            MockSession(WORKSPACE_READ_CAPABILITY),
            ws,
            {"paths": ["file1.txt", "missing.txt"]},
        )
        assert result.is_error is False
        payload = json.loads(result.content[0].text)
        assert payload["files"][0]["content"] == "content1"
        assert "error" in payload["files"][1]

    @pytest.mark.parametrize(
        "params",
        [
            {"paths": ["missing.txt", "file.txt"]},
            {"items": [{"path": "missing.txt"}, {"path": "file.txt"}]},
        ],
    )
    def test_a_missing_file_does_not_hide_the_files_after_it(
        self, params: dict[str, object]
    ) -> None:
        ws = MagicMock()
        ws.read.side_effect = [FileNotFoundError("not found"), "content"]

        result = handle_read_multiple_files(MockSession(WORKSPACE_READ_CAPABILITY), ws, params)

        payload = json.loads(result.content[0].text)
        assert result.is_error is False
        assert next(iter(payload.items())) == ("not_read", ["missing.txt"])
        assert payload["files"][1]["content"] == "content"

    def test_fail_fast_still_stops_at_a_missing_file_when_asked_for(self) -> None:
        ws = MagicMock()
        ws.read.side_effect = [FileNotFoundError("not found"), "content"]

        result = handle_read_multiple_files(
            MockSession(WORKSPACE_READ_CAPABILITY),
            ws,
            {"items": [{"path": "missing.txt"}, {"path": "file.txt"}], "fail_fast": True},
        )

        assert result.is_error is True
        assert len(json.loads(result.content[0].text)["files"]) == 1

    @pytest.mark.parametrize(
        ("params", "not_tried"),
        [
            ({"paths": ["nix", "a", "b"], "fail_fast": True}, ["a", "b"]),
            (
                {"items": [{"symbol": "zz"}, {"path": "a"}, {"symbol": "f"}]},
                ["a", {"symbol": "f"}],
            ),
            ({"items": ["no object", {"path": "a"}]}, ["a"]),
        ],
    )
    def test_a_call_that_stops_early_names_what_it_did_not_try(
        self, params: dict[str, object], not_tried: list[object]
    ) -> None:
        ws = MagicMock()
        ws.read.side_effect = FileNotFoundError("not found")

        result = handle_read_multiple_files(MockSession(WORKSPACE_READ_CAPABILITY), ws, params)

        payload = json.loads(result.content[0].text)
        assert payload["not_tried"] == not_tried
        assert len(payload["files"]) == 1

    def test_items_that_are_all_unreadable_are_an_error(self) -> None:
        ws = MagicMock()
        ws.read.side_effect = FileNotFoundError("not found")

        result = handle_read_multiple_files(
            MockSession(WORKSPACE_READ_CAPABILITY), ws, {"items": [{"path": "a"}, {"path": "b"}]}
        )

        assert result.is_error is True
        assert json.loads(result.content[0].text)["not_read"] == ["a", "b"]

    def test_missing_capability_raises(self) -> None:
        ws = MagicMock()

        with pytest.raises(CapabilityDeniedError):
            handle_read_multiple_files(MockSession(), ws, {"paths": ["file.txt"]})

    def test_non_list_paths_raises(self) -> None:
        ws = MagicMock()

        with pytest.raises(InvalidParamsError):
            handle_read_multiple_files(
                MockSession(WORKSPACE_READ_CAPABILITY), ws, {"paths": "not a list"}
            )
