from __future__ import annotations

import pytest

from ralph.mcp.tools.workspace import match_glob

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_indexed_glob_filter_matches_live_grep": (
        "compile_path_filter is removed with fts_search, its only caller; the cases still pin "
        "match_glob, which filters grep_files results"
    ),
}

_CASES = [
    ("include", "**/*.py", "setup.py", True),
    ("include", "**/*.py", "src/pkg/mod.py", True),
    ("include", "tests", "tests/test_a.py", True),
    ("include", "src/*.py", "src/sub/deep.py", False),
    ("include", "src/*.py", "src/top.py", True),
    ("include", "*.PY", "src/top.py", False),
    ("exclude", "vendor", "vendor/lib/x.py", False),
    ("exclude", "*.min.js", "web/app.min.js", False),
    ("exclude", "*.min.js", "web/app.js", True),
]


@pytest.mark.parametrize(("kind", "pattern", "path", "returned"), _CASES)
def test_indexed_glob_filter_matches_live_grep(
    kind: str, pattern: str, path: str, returned: bool
) -> None:
    live_returned = (
        match_glob(path, pattern) if kind == "include" else not match_glob(path, pattern)
    )

    assert live_returned is returned
