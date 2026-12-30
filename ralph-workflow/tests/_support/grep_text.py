from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ralph.mcp.tools.coordination import ToolContent

if TYPE_CHECKING:
    from ralph.mcp.tools.coordination import ToolResult

_ROW = re.compile(r"(\d+)([:-])(.*)")


def grep_text(result: ToolResult) -> str:
    block = result.content[0]
    assert isinstance(block, ToolContent)
    return block.text


def grep_rows(result: ToolResult) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    path = ""
    for line in grep_text(result).split("\n")[1:]:
        row = _ROW.fullmatch(line)
        if row is None:
            path = line
        elif row[2] == ":":
            rows.append({"path": path, "line": int(row[1]), "text": row[3]})
    return rows
