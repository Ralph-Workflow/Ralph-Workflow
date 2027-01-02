from __future__ import annotations

import json
import os
import re
from typing import TYPE_CHECKING

import pytest

from ralph.config.enums import AgentTransport
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server import runtime as server_runtime
from ralph.mcp.server.fitting_answer import fit_answer
from ralph.mcp.session_plan import build_session_mcp_plan
from ralph.mcp.tools.answer_limit import ANSWER_LIMIT_ENV, AnswerLimit, answer_limit
from ralph.mcp.tools.coordination import handle_read_env
from ralph.policy.models import AgentChainConfig, AgentDrainConfig, AgentsPolicy
from ralph.workspace import FsWorkspace
from tests.coordination_mock_capable_session import MockCapableSession
from tests.test_pending_merge_commit_recovery import _git

if TYPE_CHECKING:
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_very_long_path_still_leaves_the_answer_within_the_limit": (
        "Use JSON escapes to keep the encoded path long on filesystems with a short path limit."
    ),
}

_LIMIT = AnswerLimit(size=6_000, lines=60)
_AGENTS_POLICY = AgentsPolicy(
    agent_chains={"development": AgentChainConfig(agents=["any"], max_retries=1, retry_delay_ms=0)},
    agent_drains={"development": AgentDrainConfig(chain="development", drain_class="development")},
)
_CALL = re.compile(r"read_file (\{.*?\})")


class _Client:
    def __init__(self, root: Path) -> None:
        session = AgentSession(
            session_id="s", run_id="r", drain="development", capabilities={"WorkspaceRead"}
        )
        workspace = FsWorkspace(root)
        registry = server_runtime.build_ralph_tool_registry(session, workspace)
        self._server = server_runtime.McpServer(session, workspace, registry)

    def call(self, tool: str, arguments: dict[str, object]) -> dict[str, object]:
        request = server_runtime.JsonRpcRequest(
            jsonrpc="2.0",
            method="tools/call",
            msg_id=1,
            params={"name": tool, "arguments": arguments},
        )
        response, _ = self._server.handle_request(request, server_runtime.ServerState.RUNNING)
        assert response is not None and response.error is None
        return response.result


def _text(answer: dict[str, object]) -> str:
    return "\n\n".join(block["text"] for block in answer["content"])


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Client:
    monkeypatch.setenv(ANSWER_LIMIT_ENV, _LIMIT.as_env())
    return _Client(tmp_path)


def _read_to_the_end(client: _Client, arguments: dict[str, object]) -> str:
    parts: list[str] = []
    for _ in range(200):
        answer = client.call("read_file", arguments)
        assert len(_text(answer).encode()) <= _LIMIT.size, arguments
        assert len(_text(answer).split("\n")) <= _LIMIT.lines, arguments
        blocks = [block["text"] for block in answer["content"]]
        if len(blocks) == 2:
            content, hint = blocks
        elif arguments.keys() == {"path"}:
            content, hint = blocks[0], ""
        else:
            decoded = json.loads(blocks[0])
            content, hint = decoded["content"], decoded.get("next_part", "")
        parts.append(content)
        following = _CALL.search(hint)
        if following is None:
            return "".join(parts)
        arguments = json.loads(following[1])
    raise AssertionError("the suggestions never end")


_LINES = "".join(f"value_{number} = {number}\n" for number in range(900))
_TEXTS = {
    "lines": _LINES,
    "one long line": "var a=1;" * 2_000,
    "long line between short ones": f"first\n{'x' * 9_000}\nlast\n",
    "other alphabets": "Größe 漢字 🙂\n" * 700 + "漢🙂" * 2_500,
    "CRLF": "one\r\ntwo\r\n" * 800 + "y" * 7_000 + "\r\n",
    "quotes and control characters": '"\\\t\x01' * 2_000,
    "line ends of an old Mac": "one\rtwo\r" * 900 + "y" * 7_000 + "\r",
    "many short lines": "x\n" * 200,
}


def _with_plain_line_ends(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


@pytest.mark.parametrize("text", _TEXTS.values(), ids=_TEXTS)
def test_the_parts_of_a_file_add_up_to_the_file(tmp_path: Path, client: _Client, text: str) -> None:
    (tmp_path / "file.txt").write_bytes(text.encode())
    size = len(text.encode())

    assert _read_to_the_end(client, {"path": "file.txt"}) == text
    assert _read_to_the_end(client, {"path": "file.txt", "limit": size - 3}) in text
    assert _read_to_the_end(client, {"path": "file.txt", "return_metadata": True}) == text
    by_lines = _read_to_the_end(client, {"path": "file.txt", "head": 10_000})
    assert _with_plain_line_ends(by_lines) == _with_plain_line_ends(text)
    assert not (tmp_path / ".agent").exists()


@pytest.mark.parametrize("arguments", [{}, {"head": 40}])
def test_a_very_small_line_limit_still_gives_every_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arguments: dict[str, object]
) -> None:
    monkeypatch.setenv(ANSWER_LIMIT_ENV, AnswerLimit(6_000, 13).as_env())
    text = "".join(f"line {number}\n" for number in range(40))
    (tmp_path / "file.txt").write_text(text, encoding="utf-8")

    assert _read_to_the_end(_Client(tmp_path), {"path": "file.txt", **arguments}) == text


def test_a_window_ends_where_it_was_asked_to_end(tmp_path: Path, client: _Client) -> None:
    (tmp_path / "file.txt").write_text(_LINES, encoding="utf-8")
    (tmp_path / "long.txt").write_text(f"a\n{'x' * 9_000}\nb\nc\n", encoding="utf-8")
    lines = _LINES.splitlines(keepends=True)
    window = {"path": "file.txt", "line_start": 101, "line_end": 700}

    assert _read_to_the_end(client, window) == "".join(lines[100:700])
    assert _read_to_the_end(client, {"path": "file.txt", "tail": 600}) == "".join(lines[-600:])
    assert (
        _read_to_the_end(client, {"path": "file.txt", "offset": 50, "limit": 9_000})
        == (_LINES[50:9_050])
    )
    assert _read_to_the_end(client, {"path": "long.txt", "line_start": 2, "line_end": 3}) == (
        f"{'x' * 9_000}\nb\n"
    )


def test_a_shortened_file_keeps_what_else_was_asked_for(tmp_path: Path, client: _Client) -> None:
    (tmp_path / "file.txt").write_text(_LINES, encoding="utf-8")
    (tmp_path / "long.txt").write_text("x" * 90_000, encoding="utf-8")

    for path, asked_for, kept in (
        ("file.txt", {"return_metadata": True}, "content_hash"),
        ("long.txt", {"max_bytes": 20_000}, "total_bytes"),
    ):
        answer = json.loads(_text(client.call("read_file", {"path": path, **asked_for})))

        assert answer[kept]
        assert answer["truncated"] is True
        assert answer["next_part"].startswith("read_file ")


def test_a_very_long_path_still_leaves_the_answer_within_the_limit(
    tmp_path: Path, client: _Client
) -> None:
    component = "\x01" * 34 if os.pathconf(tmp_path, "PC_PATH_MAX") == 1024 else "d" * 200
    path = "/".join([component] * 9 + ["file.txt"])
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text(_LINES, encoding="utf-8")

    assert _read_to_the_end(client, {"path": path, "head": 10_000}) == _LINES
    longer = "/".join([component] * 12 + ["file.txt"])
    (tmp_path / longer).parent.mkdir(parents=True)
    (tmp_path / longer).write_text("x" * 9_000, encoding="utf-8")
    assert _LIMIT.fits(_text(client.call("read_file", {"path": longer})))


def test_the_lines_around_a_symbol_go_on_at_the_right_line(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(_LINES, encoding="utf-8")
    shown = "".join(_LINES.splitlines(keepends=True)[97:603])
    found = {"path": "a.py", "start_line": 101, "context_lines": 3, "content": shown}
    payload: dict[str, object] = {"content": [{"type": "text", "text": json.dumps(found)}]}

    fit_answer(
        payload,
        (),
        tool="read_file",
        arguments={"symbol": "a"},
        workspace=FsWorkspace(tmp_path),
        limit=_LIMIT,
    )

    answer = json.loads(payload["content"][0]["text"])
    following = json.loads(_CALL.findall(answer["next_part"])[0])
    assert following["line_start"] == 98 + answer["content"].count("\n")
    assert following["line_end"] == 603


def test_many_files_come_whole_and_the_others_are_named(tmp_path: Path, client: _Client) -> None:
    for name, size in (("a", 500), ("big", 9_000), ("c", 500), ("d", 400)):
        (tmp_path / name).write_text(name[0] * size, encoding="utf-8")

    answer = client.call("read_multiple_files", {"paths": ["a", "big", "c", "d"]})

    assert _LIMIT.fits(_text(answer))
    decoded = json.loads(_text(answer))
    assert [(file["path"], len(file["content"])) for file in decoded["files"]] == [
        ("a", 500),
        ("c", 500),
        ("d", 400),
    ]
    assert decoded["not_shown"] == ["2: big, 9000 bytes"]
    assert "Entries 2 of your list did not fit" in decoded["next_part"]
    many = client.call("read_multiple_files", {"paths": ["a", "big", *["c"] * 90]})
    assert _LIMIT.fits(_text(many))
    assert re.search(r"Entries 2, \d-92 of your list", json.loads(_text(many))["next_part"])
    assert not (tmp_path / ".agent").exists()


def test_the_names_of_many_large_files_fit_too(tmp_path: Path, client: _Client) -> None:
    names = [f"{'n' * 150}_{number}" for number in range(60)]
    for name in names:
        (tmp_path / name).write_text("x" * 6_000, encoding="utf-8")
    (tmp_path / "almost").write_text("x" * 3_200, encoding="utf-8")

    answer = client.call("read_multiple_files", {"paths": [*names, "almost"]})

    assert _LIMIT.fits(_text(answer))
    decoded = json.loads(_text(answer))
    assert 0 < len(decoded["not_shown"]) < 10
    assert decoded["next_part"].startswith("Entries 1-60 of your list")


def test_shown_files_leave_room_for_the_names_of_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: _Client
) -> None:
    limit = AnswerLimit(51_200, 2_000)
    monkeypatch.setenv(ANSWER_LIMIT_ENV, limit.as_env())
    names = [f"{'n' * 150}_{number}" for number in range(300)]
    for name in names:
        (tmp_path / name).write_text("x" * 300, encoding="utf-8")

    answer = client.call("read_multiple_files", {"paths": names})

    assert limit.fits(_text(answer))
    assert len(json.loads(_text(answer))["files"]) > 50


def test_an_answer_that_is_in_no_file_is_kept_for_reading(tmp_path: Path, client: _Client) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text(".agent/\n", encoding="utf-8")
    for number in range(149):
        (tmp_path / f"a_file_with_a_rather_long_name_{number}.py").touch()

    answer = client.call("directory_tree", {"path": "."})

    assert _LIMIT.fits(_text(answer))
    part, hint = (block["text"] for block in answer["content"])
    rest: dict[str, object] = json.loads(_CALL.findall(hint)[0])
    saved = tmp_path / str(rest["path"])
    assert saved.stat().st_mode & 0o077 == 0
    assert part + _read_to_the_end(client, rest) == saved.read_text(encoding="utf-8")
    assert len(json.loads(saved.read_text(encoding="utf-8"))["children"]) == 150
    found = client.call("search_files", {"pattern": "**/ralph-exec-*"})
    assert json.loads(_text(found))["matches"] == []


def _fit(workspace: FsWorkspace, payload: dict[str, object], *notices: str) -> None:
    fit_answer(payload, notices, tool="exec", arguments={}, workspace=workspace, limit=_LIMIT)


def test_a_notice_counts_as_part_of_the_answer(tmp_path: Path) -> None:
    for size, notice in ((5_900, "n" * 500), (9_000, "n" * 2_500)):
        payload: dict[str, object] = {"content": [{"type": "text", "text": "line\n" * (size // 5)}]}
        tall = AnswerLimit(_LIMIT.size, 5_000)

        fit_answer(
            payload,
            [notice],
            tool="exec",
            arguments={},
            workspace=FsWorkspace(tmp_path),
            limit=tall,
        )

        texts = [block["text"] for block in payload["content"]]
        assert len(texts) == 2
        assert tall.fits("\n\n".join([*texts, notice]))


def test_a_long_error_about_a_file_is_not_taken_for_its_content(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("content\n" * 10, encoding="utf-8")
    error = {"type": "text", "text": "cannot be read\n" + "why\n" * 3_000}
    payload: dict[str, object] = {"isError": True, "content": [error]}

    fit_answer(
        payload,
        (),
        tool="read_file",
        arguments={"path": "a.txt"},
        workspace=FsWorkspace(tmp_path),
        limit=_LIMIT,
    )

    assert payload["content"][0]["text"].startswith("cannot be read\nwhy\n")


def test_saved_answers_go_after_a_day(tmp_path: Path) -> None:
    for name in ("old", "new"):
        text = f"{name}\n" * 3_000
        _fit(FsWorkspace(tmp_path), {"content": [{"type": "text", "text": text}]})
        saved = list((tmp_path / ".agent/tmp").glob("ralph-exec-*.txt"))
        assert [path.read_text(encoding="utf-8")[:3] for path in saved] == [name]
        os.utime(saved[0], (1, 1))


def test_commands_of_the_agent_do_not_inherit_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ANSWER_LIMIT_ENV, "1:1")

    seen = handle_read_env(MockCapableSession(), FsWorkspace(tmp_path), {"name": ANSWER_LIMIT_ENV})

    assert "1:1" not in seen.content[0].text


def test_an_error_stays_an_error_and_pictures_stay(tmp_path: Path) -> None:
    picture = {"type": "image", "data": "AAAA", "mimeType": "image/png"}
    text = {"type": "text", "text": "it failed\n" + "line\n" * 3_000}
    payload: dict[str, object] = {"isError": True, "content": [picture, text, picture]}

    _fit(FsWorkspace(tmp_path), payload, "n" * 1_000)

    first, part, hint, last = payload["content"]
    assert payload["isError"] is True
    assert (first, last) == (picture, picture)
    assert part["text"].startswith("it failed\n")
    assert _LIMIT.fits("\n\n".join([part["text"], hint["text"], "n" * 1_000]))


def test_a_long_text_in_json_is_saved_with_real_lines(tmp_path: Path) -> None:
    answer = json.dumps({"job_id": "j1", "stdout": "line\n" * 3_000, "status": "done"})
    payload: dict[str, object] = {"content": [{"type": "text", "text": answer}]}

    _fit(FsWorkspace(tmp_path), payload)

    part = payload["content"][0]["text"]
    assert json.loads(part.partition("\n\n")[0]) == {"job_id": "j1", "status": "done"}
    assert "\nstdout:\nline\nline\n" in part


def test_the_first_part_arrives_when_nothing_can_be_saved(tmp_path: Path) -> None:
    (tmp_path / ".agent").write_text("no folder", encoding="utf-8")
    payload: dict[str, object] = {"content": [{"type": "text", "text": "line\n" * 3_000}]}

    _fit(FsWorkspace(tmp_path), payload)

    part, hint = payload["content"]
    assert part["text"].startswith("line\nline\n")
    assert "could not be saved" in hint["text"]


@pytest.mark.parametrize("limit", [None, "60000:3000"])
def test_an_answer_within_the_limit_stays_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str | None
) -> None:
    (tmp_path / "file.txt").write_text(_LINES, encoding="utf-8")
    calls = [
        ("read_file", {"path": "file.txt"}),
        ("read_file", {"path": "file.txt", "head": 800}),
        ("read_multiple_files", {"paths": ["file.txt", "file.txt"]}),
        ("directory_tree", {"path": "."}),
    ]
    monkeypatch.delenv(ANSWER_LIMIT_ENV, raising=False)
    plain = [_Client(tmp_path).call(*call) for call in calls]
    monkeypatch.setattr("ralph.mcp.server.fitting_answer.spill_output", None)
    if limit is not None:
        monkeypatch.setenv(ANSWER_LIMIT_ENV, limit)

    assert [_Client(tmp_path).call(*call) for call in calls] == plain
    assert plain[0]["content"] == [{"type": "text", "text": _LINES}]


def _planned(transport: AgentTransport, root: Path) -> AnswerLimit | None:
    plan = build_session_mcp_plan(
        transport=transport,
        drain="development",
        workspace_path=root,
        agents_policy=_AGENTS_POLICY,
    )
    return answer_limit(dict(plan.server_env or {}))


def test_the_limit_is_the_one_opencode_is_configured_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("OPENCODE_TEST_HOME", str(tmp_path))
    assert _planned(AgentTransport.OPENCODE, tmp_path) == AnswerLimit(51_200, 2_000)
    (tmp_path / "opencode.json").write_text('{"tool_output": {"max_bytes": 9000}}')
    assert _planned(AgentTransport.OPENCODE, tmp_path) == AnswerLimit(9_000, 2_000)
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", '{"tool_output": {"max_lines": 70}}')
    assert _planned(AgentTransport.OPENCODE, tmp_path) == AnswerLimit(9_000, 70)


@pytest.mark.parametrize("transport", [AgentTransport.CODEX, AgentTransport.CLAUDE])
def test_other_clients_get_every_answer_whole(tmp_path: Path, transport: AgentTransport) -> None:
    assert _planned(transport, tmp_path) is None
