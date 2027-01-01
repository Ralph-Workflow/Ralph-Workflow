from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.bridge import build_ralph_tool_registry
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

_SUMMARY = "For the changed lines per file use format 'summary'."
_OF_A_COMMIT = (
    "use git_diff with ref 'COMMIT~1..COMMIT' and format 'summary'. "
    "The first commit has no COMMIT~1."
)
_OF_A_RANGE = "use git_diff with ref 'A..B' and format 'summary'."


def _refusal(root: Path, tool: str, params: dict[str, object]) -> str:
    session = AgentSession(
        session_id="s",
        run_id="r",
        drain="development",
        capabilities={"GitStatusRead", "GitDiffRead"},
    )
    with pytest.raises(InvalidParamsError) as caught:
        build_ralph_tool_registry(session, FsWorkspace(root)).dispatch(tool, params)
    return str(caught.value)


@pytest.mark.parametrize(
    ("tool", "params", "advice"),
    [
        ("git_diff", {"stat": True}, _SUMMARY),
        ("git_diff", {"diffStat": True}, _SUMMARY),
        ("git_diff", {"format": "stat"}, _SUMMARY),
        ("git_show", {"ref": "HEAD", "stat_only": True}, _OF_A_COMMIT),
        ("git_show", {"ref": "HEAD", "format": "stat"}, _OF_A_COMMIT),
        ("git_show", {"ref": "HEAD", "arguments": ["--stat"]}, _OF_A_COMMIT),
        ("git_log", {"show-stat": True}, _OF_A_RANGE),
        ("git_log", {"args": "--shortstat"}, _OF_A_RANGE),
        ("git_log", {"format": "numstat"}, _OF_A_RANGE),
        ("git_status", {"format": "stat"}, "use git_diff with format 'summary'."),
    ],
)
def test_the_refusal_names_the_call_that_counts(
    tmp_path: Path, tool: str, params: dict[str, object], advice: str
) -> None:
    assert _refusal(tmp_path, tool, params).endswith(advice)


def test_the_usual_advice_stays_beside_it(tmp_path: Path) -> None:
    said = _refusal(tmp_path, "git_show", {"ref": "HEAD", "stat_only": True})

    assert "'COMMIT:PATH'" in said


@pytest.mark.parametrize("params", [{"stat_only": True}, {"format": "stat"}])
def test_the_other_tool_is_named_as_the_client_knows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, params: dict[str, object]
) -> None:
    monkeypatch.setenv("RALPH_MCP_TOOL_NAME_PREFIX", "ralph_")

    assert "use ralph_git_diff with ref" in _refusal(
        tmp_path, "git_show", {"ref": "HEAD", **params}
    )


@pytest.mark.parametrize(
    ("tool", "params"),
    [
        ("git_show", {"ref": "HEAD", "arguments": ["--name-status"]}),
        ("git_diff", {"status": True}),
        ("git_diff", {"state": "x"}),
        ("git_show", {"ref": "HEAD", "format": "oneline"}),
        ("git_log", {"format": 7}),
    ],
)
def test_another_refusal_does_not_talk_about_counts(
    tmp_path: Path, tool: str, params: dict[str, object]
) -> None:
    assert "changed lines per file" not in _refusal(tmp_path, tool, params)
