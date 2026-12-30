from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ralph.mcp.tools.coordination import (
    CapabilityDeniedError,
    InvalidParamsError,
)
from ralph.mcp.tools.workspace import (
    WORKSPACE_READ_CAPABILITY,
    handle_search_files,
)
from ralph.workspace.fs import FsWorkspace
from tests.mock_session import MockSession

MEDIA_READ_CAPABILITY = "media.read"
DEFAULT_MAX_INLINE_BYTES = 5_242_880


class TestHandleSearchFiles:
    def test_search_finds_matching_files(self) -> None:
        ws = MagicMock()
        ws.iter_files.return_value = ("main.py", "test.py")
        ws.is_dir.return_value = False
        ws.is_file.return_value = True

        result = handle_search_files(
            MockSession(WORKSPACE_READ_CAPABILITY),
            ws,
            {"pattern": "*.py", "path": "."},
        )
        assert result.is_error is False
        payload = json.loads(result.content[0].text)
        assert "main.py" in payload["matches"]
        assert "test.py" in payload["matches"]

    def test_search_with_exclude(self) -> None:
        ws = MagicMock()
        ws.iter_files.return_value = ("file.py", "test_file.py")

        result = handle_search_files(
            MockSession(WORKSPACE_READ_CAPABILITY),
            ws,
            {"pattern": "*.py", "path": ".", "exclude": ["test_*.py"]},
        )
        assert result.is_error is False
        payload = json.loads(result.content[0].text)
        assert "file.py" in payload["matches"]
        assert "test_file.py" not in payload["matches"]

    def test_search_with_limit(self) -> None:
        ws = MagicMock()
        ws.iter_files.return_value = ("file1.py", "file2.py", "file3.py")

        result = handle_search_files(
            MockSession(WORKSPACE_READ_CAPABILITY),
            ws,
            {"pattern": "*.py", "path": ".", "limit": 2},
        )
        assert result.is_error is False
        payload = json.loads(result.content[0].text)
        assert payload["truncated"] is True
        assert len(payload["matches"]) == 2

    def test_search_missing_capability_raises(self) -> None:
        ws = MagicMock()

        with pytest.raises(CapabilityDeniedError):
            handle_search_files(MockSession(), ws, {"pattern": "*", "path": "."})

    @pytest.mark.parametrize(
        ("params", "message"),
        [
            ({"path": "missing"}, "'missing' does not exist"),
            ({"path": "a.py"}, "'a.py' is a file"),
            ({"path": "../elsewhere"}, "outside workspace root"),
            ({"path": ".", "max_results": 5}, "does not accept: max_results. Accepted"),
        ],
    )
    def test_a_wrong_call_says_what_is_wrong(
        self, tmp_path: Path, params: dict[str, object], message: str
    ) -> None:
        (tmp_path / "a.py").write_text("")

        with pytest.raises(InvalidParamsError, match=message):
            handle_search_files(
                MockSession(WORKSPACE_READ_CAPABILITY),
                FsWorkspace(tmp_path),
                {"pattern": "*.py", **params},
            )


@pytest.mark.parametrize("arguments", [{}, {"path": None}])
def test_a_file_search_without_a_path_covers_the_workspace(
    tmp_path: Path, arguments: dict[str, object]
) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("guide\n")

    result = handle_search_files(
        MockSession(WORKSPACE_READ_CAPABILITY),
        FsWorkspace(tmp_path),
        {"pattern": "**/*.md", **arguments},
    )

    assert json.loads(result.content[0].text)["matches"] == ["docs/guide.md"]
