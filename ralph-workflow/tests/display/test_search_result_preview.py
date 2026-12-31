from __future__ import annotations

import pytest

from ralph.display.edit_preview import preview_record_text


@pytest.mark.parametrize("notice", ["", "NOT SEARCHED, these paths do not exist: 'c.py'\n"])
def test_a_grep_result_shows_each_match_with_its_file(notice: str) -> None:
    content = f"{notice}2 matches in 2 files\n\na.py\n3-import os\n4:def foo():\n\nb/c.py\n12:foo()"

    record, _ = preview_record_text(
        "mcp__ralph__grep_files", {"input": {"path": ".", "content": content}}
    )

    assert record.splitlines()[1:] == ["  a.py:   4 def foo():", "  b/c.py:  12 foo()"]
