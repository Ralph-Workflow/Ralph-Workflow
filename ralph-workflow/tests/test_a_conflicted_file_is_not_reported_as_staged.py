from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from ralph.mcp.tools.git_read import GIT_STATUS_READ_CAPABILITY, handle_git_status
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot


def _answer(
    monkeypatch: pytest.MonkeyPatch, root: Path, porcelain: str
) -> tuple[dict[str, object], dict[str, dict[str, object]]]:
    monkeypatch.setattr(
        "ralph.mcp.tools.git_read.resolve_git_cwd",
        lambda *, workspace_root, requested_cwd: (root, False, None),
    )
    monkeypatch.setattr(
        "ralph.mcp.tools.git_read.run_git_command_lenient",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, porcelain.encode(), b""),
    )
    result = handle_git_status(
        MockSession({GIT_STATUS_READ_CAPABILITY}), MockWorkspaceRoot(root), {"format": "compact"}
    )
    payload = json.loads(result.content[0].text)
    return payload, {card["path"]: card for card in payload["paths"]}


@pytest.mark.parametrize("code", ["DD", "AU", "UD", "UA", "DU", "AA", "UU"])
def test_every_unmerged_code_is_a_conflict_and_comes_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    payload, cards = _answer(
        monkeypatch, tmp_path, f" M a.py\nM  b.py\n{code} vendor/z.py\n?? c.py\n"
    )

    assert cards["vendor/z.py"]["role"] == "conflicted"
    assert next(iter(cards)) == "vendor/z.py"
    assert [
        payload[name]
        for name in ("changed_count", "conflicted_count", "staged_count", "unstaged_count")
    ] == [4, 1, 1, 1]
    assert "not reconciled yet" in str(payload["conflict_note"])


@pytest.mark.parametrize("code", ["MM", "AM", "RM", "MD"])
def test_a_staged_file_with_further_changes_does_not_look_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    payload, cards = _answer(monkeypatch, tmp_path, f"{code} a.py\nM  b.py\n")

    assert cards["a.py"]["role"] == "staged"
    assert cards["a.py"]["partly_staged"] is True
    assert "partly_staged" not in cards["b.py"]
    assert payload["staged_count"] == 2
    assert payload["partly_staged_count"] == 1
    assert payload["conflicted_count"] == 0
    assert "conflict_note" not in payload
