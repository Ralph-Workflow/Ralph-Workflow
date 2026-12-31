from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

import ralph.mcp.tools
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_ENV
from ralph.mcp.tools.exec import check_version_control, exec_usage_hints, parse_exec_params
from ralph.mcp.tools.exec_stream_capture import StreamCapture
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.names import RalphToolName

if TYPE_CHECKING:
    from collections.abc import Iterator

_PREFIX: Final = "mcp__ralph__"
_ONE_WORD: Final = "|".join(tool.value for tool in RalphToolName if "_" not in tool.value)
_BARE: Final = re.compile(rf"(?<![\w./`-])(?:{_ONE_WORD})(?![\w/`(-]|\.\w)")
_THING_OF_THE_TOOL: Final = re.compile(r"exec (?:job|spill|slots)\b")


def _bare_names() -> Iterator[str]:
    for source in sorted(Path(ralph.mcp.tools.__file__).parent.rglob("*.py")):
        text = source.read_text(encoding="utf-8")
        if _BARE.search(text) is None:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                words = _THING_OF_THE_TOOL.sub("", node.value)
                if " " in words.strip() and _BARE.search(words) is not None:
                    yield f"{source.name}:{node.lineno}: {node.value!r}"


def test_a_tool_whose_name_is_an_ordinary_word_is_always_marked_as_a_name() -> None:
    assert list(_bare_names()) == []


def _nul_refusal() -> str:
    with pytest.raises(InvalidParamsError) as refused:
        parse_exec_params({"command": "echo a\x00b"})
    return str(refused.value)


def _long_output(folder: Path) -> str:
    path = folder / "out.txt"
    capture = StreamCapture()
    capture.append(b"line\n" * 100_000, lambda: (path, path.open("wb")))
    capture.finish()
    return capture.reply_text("stdout")


def test_the_replies_name_exec_as_the_client_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, _PREFIX)

    replies = [
        str(check_version_control("git", ["push"])),
        str(check_version_control("git", ["branch", "x"])),
        str(check_version_control("git", ["reflog", "expire"])),
        str(check_version_control("git", ["diff", "--ext-diff"])),
        str(check_version_control("hg", ["log"])),
        *exec_usage_hints([("git", ["status"])], None),
        _nul_refusal(),
        _long_output(tmp_path),
    ]

    for reply in replies:
        assert f"`{_PREFIX}exec`" in reply
        assert "`exec`" not in reply
