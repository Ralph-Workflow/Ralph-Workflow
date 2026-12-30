from __future__ import annotations

import shutil
import tracemalloc
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.workspace import WORKSPACE_READ_CAPABILITY, handle_grep_files
from ralph.workspace.fs import FsWorkspace
from tests._support.grep_text import grep_rows, grep_text
from tests.mock_session import MockSession

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.mcp.tools.coordination import ToolResult

pytestmark = pytest.mark.timeout_seconds(5)

_MILLION_X = "head -c 1000000 /dev/zero | tr '\\0' x"


def _no_rg() -> str | None:
    return None


def _installed_rg() -> str | None:
    return shutil.which("rg")


def _grep(root: Path, find_rg: Callable[[], str | None], **params: object) -> ToolResult:
    return handle_grep_files(
        MockSession(WORKSPACE_READ_CAPABILITY),
        FsWorkspace(root),
        {"pattern": "needle", **params},
        find_rg=find_rg,
    )


@pytest.fixture(
    params=[
        pytest.param(_no_rg, id="in-process"),
        pytest.param(
            _installed_rg,
            id="rg",
            marks=pytest.mark.skipif(_installed_rg() is None, reason="rg is not installed"),
        ),
    ]
)
def engine(request: pytest.FixtureRequest) -> Callable[[], str | None]:
    selected: Callable[[], str | None] = request.param
    return selected


@pytest.mark.parametrize(
    ("before", "after"), [(0, 300_000), (300_000, 0), (150_000, 150_000), (32_760, 40_000)]
)
def test_a_match_in_a_long_line_is_shown_with_its_place(
    tmp_path: Path, engine: Callable[[], str | None], before: int, after: int
) -> None:
    line = f"{'é' * before}needle{'b' * after}"
    (tmp_path / "a").write_text(f"first\n{line}\nneedle\n")

    result = _grep(tmp_path, engine)
    rows = grep_rows(result)
    assert [row["line"] for row in rows] == [2, 3]
    shown = str(rows[0]["text"])
    assert "needle" in shown
    assert "\N{REPLACEMENT CHARACTER}" not in shown
    assert len(shown) < 700
    assert shown.startswith("[...]") is (before > 0)
    assert ("[...] [" in shown) is (after > 0)
    size = len(line.encode())
    assert shown.endswith(f"[line has {size} bytes, the match starts at byte {2 * before + 1}]")
    assert rows[1]["text"] == "needle"


def test_a_long_context_line_is_cut_too(tmp_path: Path, engine: Callable[[], str | None]) -> None:
    (tmp_path / "a").write_text(f"{'x' * 200_000}\nneedle\n")

    text = grep_text(_grep(tmp_path, engine, context_before=1))
    assert "[line has 200000 bytes]" in text
    assert "2:needle" in text
    assert len(text) < 1000


def test_a_line_of_the_search_output_is_read_in_bounded_parts(tmp_path: Path) -> None:
    program = tmp_path / "rg"
    program.write_text(
        "#!/bin/sh\n"
        "printf './a\\0001:10000001:'\n"
        f"for part in 1 2 3 4 5 6 7 8 9 10; do {_MILLION_X}; done\n"
        "printf needle\n"
        f"for part in 1 2 3 4 5 6 7 8 9 10; do {_MILLION_X}; done\n"
        "printf '\\n./a\\0002:1:needle\\n'\n"
    )
    program.chmod(0o755)
    (tmp_path / "a").write_text("")

    tracemalloc.start()
    try:
        result = _grep(tmp_path, lambda: str(program))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    rows = grep_rows(result)
    assert "[line has 20000006 bytes, the match starts at byte 10000001]" in str(rows[0]["text"])
    assert "xneedlex" in str(rows[0]["text"])
    assert rows[1]["line"] == 2
    assert peak < 3_000_000
