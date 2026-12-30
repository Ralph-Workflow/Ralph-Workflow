#!/usr/bin/env python3

from __future__ import annotations

import json
import os
import re
import sys
import uuid
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.protocol._preflight_error import PreflightError
from ralph.mcp.protocol._startup_http import post_http_jsonrpc

ENDPOINT_ENV = "RALPH_MCP_ENDPOINT"
SECRET_ENV = "RALPH_BROKER_SECRET"
RUN_ID_ENV = "RALPH_RUN_ID"
OUTPUT_FILE_ENV = "MOCK_MULTIMODAL_OUTPUT_FILE"
SKIP_MEDIA_ENV = "MOCK_MULTIMODAL_SKIP_MEDIA"
IGNORE_RESPONSE_ENV = "MOCK_MULTIMODAL_IGNORE_RESPONSE"
TRANSPORT_ENV = "MOCK_MULTIMODAL_TRANSPORT"
CODEX_VERSION_ENV = "MOCK_MULTIMODAL_CODEX_VERSION"


def _canonical_run_id_for_transport(transport: str, run_id: str) -> str:
    return run_id


def _emit_json(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _emit_text_line(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _emit_claude_init(session_id: str, run_id: str) -> None:
    _emit_json({"type": "system", "subtype": "session_start", "session_id": session_id})
    _emit_json(
        {
            "type": "message_start",
            "message": {"id": f"msg_{run_id}", "role": "assistant", "content": []},
        }
    )


def _emit_claude_assistant_text(text: str) -> None:
    _emit_json(
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        }
    )
    _emit_json(
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        }
    )
    _emit_json({"type": "content_block_stop", "index": 0})


def _emit_claude_tool_use(name: str, arguments: dict[str, Any], call_id: str) -> None:
    _emit_json(
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": call_id, "name": name, "input": arguments}],
            },
        }
    )


def _emit_claude_tool_result(call_id: str, content: str, *, is_error: bool = False) -> None:
    block: dict[str, Any] = {"type": "tool_result", "tool_use_id": call_id}
    if is_error:
        block["is_error"] = True
    block["content"] = content
    _emit_json({"type": "user", "message": {"role": "user", "content": [block]}})


def _emit_claude_stop() -> None:
    _emit_json({"type": "message_stop"})


def _emit_claude_session_id_line(session_id: str) -> None:
    _emit_text_line(f"Claude session ready. Session ID: {session_id}")


def _emit_agy_init(model: str, session_id: str) -> None:
    _emit_json(
        {
            "event": "init",
            "conversation_id": session_id,
            "init": {
                "model": model,
                "cwd": ".",
                "tools": [
                    "read_media",
                    "read_image",
                    "write_file",
                    "ralph_submit_md_artifact",
                    "declare_complete",
                ],
                "permission_mode": "always-proceed",
            },
        }
    )


def _emit_agy_text_delta(text: str, session_id: str, step_index: int) -> None:
    _emit_json(
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": session_id,
                "step_index": step_index,
                "state": "DONE",
                "step_type": "agent_response",
                "text_delta": text,
            },
        }
    )


def _emit_agy_tool_call(
    name: str, parameters: dict[str, Any], session_id: str, step_index: int
) -> None:
    info: dict[str, Any] = {"name": name, "parameters": parameters}
    _emit_json(
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": session_id,
                "step_index": step_index,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": name,
                "tool_info": info,
            },
        }
    )
    _emit_json(
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": session_id,
                "step_index": step_index,
                "state": "DONE",
                "step_type": "tool",
                "tool_name": name,
                "duration_seconds": 0.01,
                "tool_info": info,
            },
        }
    )


def _emit_agy_result(session_id: str, status: str = "SUCCESS") -> None:
    _emit_json(
        {
            "event": "result",
            "result": {
                "conversation_id": session_id,
                "status": status,
                "duration_seconds": 0.5,
                "num_turns": 1,
                "usage": {"input_tokens": 64, "output_tokens": 32, "total_tokens": 96},
            },
        }
    )


def _emit_cursor_init(session_id: str, model: str = "auto") -> None:
    _emit_json(
        {
            "type": "system",
            "subtype": "init",
            "session_id": session_id,
            "model": model,
            "message": f"cursor session {session_id} initialized with model {model}",
        }
    )


def _emit_cursor_assistant_text(text: str) -> None:
    _emit_json(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        }
    )


def _emit_cursor_tool_call(name: str, args: dict[str, Any]) -> None:
    _emit_json(
        {
            "type": "tool_call",
            "subtype": "started",
            "toolName": name,
            "args": args,
        }
    )


def _emit_cursor_tool_result(name: str, output: str) -> None:
    _emit_json(
        {
            "type": "tool_result",
            "toolName": name,
            "result": output,
        }
    )


def _emit_cursor_stop() -> None:
    _emit_json({"type": "result"})


def _emit_opencode_init(session_id: str) -> None:
    _emit_json(
        {
            "type": "step_start",
            "sessionID": session_id,
            "id": "step-init",
            "part": {"id": "part-init"},
        }
    )


def _emit_opencode_text(text: str) -> None:
    _emit_json({"type": "text", "part": {"text": text}})


def _emit_opencode_tool_call(name: str, args: dict[str, Any], call_id: str) -> None:
    _emit_json(
        {
            "type": "tool_use",
            "sessionID": "oc-session",
            "part": {
                "id": call_id,
                "tool": f"ralph_{name}" if not name.startswith("ralph_") else name,
                "state": {"status": "running", "input": args},
                "callID": call_id,
            },
        }
    )


def _emit_opencode_tool_result(name: str, output: str, call_id: str) -> None:
    _emit_json(
        {
            "type": "tool_result",
            "sessionID": "oc-session",
            "result": output,
            "part": {
                "id": call_id,
                "tool": f"ralph_{name}" if not name.startswith("ralph_") else name,
                "callID": call_id,
            },
        }
    )


def _emit_opencode_done() -> None:
    _emit_json({"type": "done"})


def _emit_codex_init(session_id: str) -> None:
    _emit_json({"type": "session", "id": session_id})


def _emit_codex_text(text: str) -> None:
    _emit_json({"type": "text", "content": text})


def _emit_codex_tool_call(name: str, args: dict[str, Any]) -> None:
    _emit_json({"type": "tool_use", "tool": name, "input": args})


def _emit_codex_tool_result(_name: str, output: str) -> None:
    _emit_json({"type": "tool_result", "result": output})


def _emit_codex_stop() -> None:
    _emit_json({"type": "done"})


def _emit_pi_init(session_id: str) -> None:
    _emit_json({"type": "session", "id": session_id})


def _emit_pi_text(text: str) -> None:
    _emit_json({"type": "message_end", "message": {"content": [{"type": "text", "text": text}]}})


def _emit_pi_tool_call(name: str, args: dict[str, Any]) -> None:
    _emit_json({"type": "tool_execution_start", "toolName": name, "args": args})


def _emit_pi_tool_result(name: str, output: str) -> None:
    _emit_json(
        {
            "type": "tool_execution_end",
            "toolName": name,
            "result": {"content": [{"type": "text", "text": output}]},
        }
    )


def _emit_pi_stop() -> None:
    _emit_json({"type": "agent_end"})


def _emit_nanocoder_text(text: str) -> None:
    _emit_text_line(text)


def _emit_nanocoder_tool(name: str) -> None:
    _emit_text_line(f"⚒ Executed {name}")


def _emit_nanocoder_tool_call(name: str) -> None:
    _emit_text_line(f"[plain] tool: {name}")


def _emit_nanocoder_session_id_line(session_id: str) -> None:
    _emit_text_line(f"Claude session ready. Session ID: {session_id}")


def _emit_kimi_init(session_id: str) -> None:
    _emit_json({"role": "meta", "type": "system.version", "version": "0.36.1"})
    _emit_json(
        {
            "role": "meta",
            "type": "session.resume_hint",
            "session_id": session_id,
            "command": f"kimi -S {session_id}",
        }
    )


def _emit_kimi_assistant_text(text: str) -> None:
    _emit_json({"role": "assistant", "content": text})


def _emit_kimi_tool_call(name: str, arguments: dict[str, Any], call_id: str) -> None:
    _emit_json(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "type": "function",
                    "id": call_id,
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }
            ],
        }
    )


def _emit_kimi_tool_result(call_id: str, content: str) -> None:
    _emit_json({"role": "tool", "tool_call_id": call_id, "content": content})


def _emit_kimi_stop() -> None:
    _emit_text_line("[DONE]")


def _make_emit_functions(transport: str) -> dict[str, Callable[..., None] | None]:
    emitters = {
        "claude": (
            _emit_claude_session_id_line,
            _emit_claude_init,
            _emit_claude_assistant_text,
            _emit_claude_tool_use,
            _emit_claude_tool_result,
            _emit_claude_stop,
        ),
        "agy": (
            None,
            _emit_agy_init,
            _emit_agy_text_delta,
            _emit_agy_tool_call,
            None,
            _emit_agy_result,
        ),
        "cursor": (
            None,
            _emit_cursor_init,
            _emit_cursor_assistant_text,
            _emit_cursor_tool_call,
            _emit_cursor_tool_result,
            _emit_cursor_stop,
        ),
        "opencode": (
            None,
            _emit_opencode_init,
            _emit_opencode_text,
            _emit_opencode_tool_call,
            _emit_opencode_tool_result,
            _emit_opencode_done,
        ),
        "codex": (
            None,
            _emit_codex_init,
            _emit_codex_text,
            _emit_codex_tool_call,
            _emit_codex_tool_result,
            _emit_codex_stop,
        ),
        "pi": (
            None,
            _emit_pi_init,
            _emit_pi_text,
            _emit_pi_tool_call,
            _emit_pi_tool_result,
            _emit_pi_stop,
        ),
        "nanocoder": (
            _emit_nanocoder_session_id_line,
            None,
            _emit_nanocoder_text,
            _emit_nanocoder_tool_call,
            _emit_nanocoder_tool,
            _emit_nanocoder_text,
        ),
        "kimi": (
            None,
            _emit_kimi_init,
            _emit_kimi_assistant_text,
            _emit_kimi_tool_call,
            _emit_kimi_tool_result,
            _emit_kimi_stop,
        ),
    }
    resolved = emitters.get("claude" if transport == "claude-headless" else transport)
    if resolved is None:
        raise ValueError(f"unknown transport {transport!r}")
    session_id_line, init, text, tool_call, tool_result, stop = resolved
    return {
        "session_id_line": session_id_line,
        "init": init,
        "text": text,
        "tool_call": tool_call,
        "tool_result": tool_result,
        "stop": stop,
    }


def _shake_hands_as_codex(endpoint: str) -> None:
    version = os.environ.get(CODEX_VERSION_ENV, "0.180.0")
    if _resolve_transport() != "codex" or not version:
        return
    params = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "codex-mcp-client", "version": version},
    }
    post_http_jsonrpc(
        endpoint, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": params}
    )


def _dispatch(endpoint: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    return post_http_jsonrpc(endpoint, payload)


def _extension_path() -> str:
    extension_path = os.environ.get("RALPH_PI_MCP_EXTENSION", "")
    if not extension_path and "--extension" in sys.argv:
        extension_index = sys.argv.index("--extension")
        if extension_index + 1 < len(sys.argv):
            return sys.argv[extension_index + 1]
    return extension_path


def _endpoint_from_extension(extension_path: str) -> str:
    try:
        extension_source = DEFAULT_FILE_BACKEND.read_text(
            Path(extension_path),
            encoding="utf-8",
        )
    except OSError:
        return ""
    endpoint_match = re.search(r'^const ENDPOINT = "([^"]+)";', extension_source, re.MULTILINE)
    return endpoint_match.group(1) if endpoint_match is not None else ""


def _endpoint_from_opencode_config() -> str:
    try:
        config = json.loads(os.environ.get("OPENCODE_CONFIG_CONTENT", ""))
    except json.JSONDecodeError:
        return ""
    if not isinstance(config, dict) or not isinstance(mcp := config.get("mcp"), dict):
        return ""
    for definition in mcp.values():
        if isinstance(definition, dict):
            url = definition.get("url") or definition.get("endpoint")
            if isinstance(url, str) and url:
                return url
    return ""


def _read_env_or_fail() -> tuple[str, str, str]:
    endpoint = (
        os.environ.get(ENDPOINT_ENV, "")
        or _endpoint_from_extension(_extension_path())
        or _endpoint_from_opencode_config()
        or os.environ.get("MCP_URL", "")
    )
    output_file = os.environ.get(OUTPUT_FILE_ENV, "")
    run_id = os.environ.get(RUN_ID_ENV) or os.environ.get("RALPH_MCP_RUN_ID") or "multimodal-smoke"
    return endpoint, output_file, run_id


def _read_behavior_flags() -> tuple[bool, bool]:
    skip_media = os.environ.get(SKIP_MEDIA_ENV) == "1"
    ignore_response = os.environ.get(IGNORE_RESPONSE_ENV) == "1"
    return skip_media, ignore_response


def _resolve_transport() -> str:
    transport = os.environ.get(TRANSPORT_ENV, "claude")
    if transport not in (
        "claude",
        "claude-headless",
        "agy",
        "cursor",
        "opencode",
        "nanocoder",
        "codex",
        "pi",
        "kimi",
    ):
        transport = "claude"
    return transport


def _extract_server_uri(first_response: dict[str, Any]) -> str | None:
    sys.stderr.write(
        f"mock_multimodal_agent: extract_server_uri input={json.dumps(first_response, default=str)[:1000]!r}\n"
    )
    result = first_response.get("result") if isinstance(first_response, dict) else None
    if not isinstance(result, dict):
        sys.stderr.write(f"mock_multimodal_agent: result not dict, got {type(result)!r}\n")
        return None
    content = result.get("content", [])
    if not isinstance(content, list):
        sys.stderr.write(f"mock_multimodal_agent: content not list, got {type(content)!r}\n")
        return None
    for block in content:
        if isinstance(block, dict) and block.get("type") == "resource_link":
            uri = block.get("uri")
            if isinstance(uri, str):
                sys.stderr.write(f"mock_multimodal_agent: found resource_link uri={uri!r}\n")
                return uri
    sys.stderr.write("mock_multimodal_agent: no resource_link uri found in content\n")
    return None


def _refusal_text(response: dict[str, Any]) -> str:
    result = response.get("result")
    content = result.get("content", []) if isinstance(result, dict) else []
    texts = [block.get("text", "") for block in content if block.get("type") == "text"]
    return " ".join(" ".join(texts).split())


def _extract_metadata_envelope(metadata_response: dict[str, Any]) -> tuple[int | None, str | None]:
    result = metadata_response.get("result") if isinstance(metadata_response, dict) else None
    if not isinstance(result, dict):
        return None, None
    content = result.get("content", [])
    if not isinstance(content, list):
        return None, None
    for block in content:
        if isinstance(block, dict):
            text = block.get("text")
            if isinstance(text, str) and text:
                try:
                    payload = json.loads(text)
                except json.JSONDecodeError:
                    return None, None
                if isinstance(payload, dict):
                    width = payload.get("width")
                    height = payload.get("height")
                    sha = payload.get("sha256")
                    if isinstance(width, int) and isinstance(height, int):
                        return width, sha if isinstance(sha, str) else None
                break
    return None, None


def _run_dispatch(
    endpoint: str,
    *,
    skip_media: bool,
    ignore_response: bool,
) -> tuple[bool, str | None, int, int, str]:
    width = 40
    height = 24
    mint_handle: str | None = None
    if skip_media:
        return True, mint_handle, width, height, ""
    try:
        _shake_hands_as_codex(endpoint)
        first = _dispatch(
            endpoint,
            "read_media",
            {"path": "smoke-fixture.png", "format": "inline"},
        )
    except (PreflightError, OSError, json.JSONDecodeError):
        return False, mint_handle, width, height, ""
    server_uri = _extract_server_uri(first)
    refusal = "" if server_uri is not None else _refusal_text(first)
    if not ignore_response and server_uri is not None:
        try:
            _dispatch(
                endpoint,
                "read_media",
                {"path": server_uri, "format": "inline"},
            )
        except (PreflightError, OSError, json.JSONDecodeError) as exc:
            sys.stderr.write(f"mock_multimodal_agent: read_media(replay) failed: {exc}\n")
        try:
            metadata = _dispatch(
                endpoint,
                "read_image",
                {"path": "smoke-fixture.png", "format": "metadata"},
            )
            meta_width, _meta_sha = _extract_metadata_envelope(metadata)
            if isinstance(meta_width, int):
                width = meta_width
        except (PreflightError, OSError, json.JSONDecodeError) as exc:
            sys.stderr.write(f"mock_multimodal_agent: read_image failed: {exc}\n")
        mint_handle = server_uri
    elif ignore_response:
        mint_handle = f"ralph://media/{uuid.uuid4()}"
    return True, mint_handle, width, height, refusal


def _fixture_geometry_from_disk(workspace_root: Path) -> tuple[int, int, str] | None:
    import hashlib
    import struct

    fixture_path = workspace_root / "smoke-fixture.png"
    if not fixture_path.is_file():
        return None
    try:
        body = DEFAULT_FILE_BACKEND.read_bytes(fixture_path)
    except OSError:
        return None
    if len(body) < 24:
        return None
    if body[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width, height = struct.unpack(">II", body[16:24])
    sha = hashlib.sha256(body).hexdigest()
    return width, height, sha


def _first_idat_payload(body: bytes) -> bytes | None:
    cursor = 8
    while cursor + 8 <= len(body):
        length = int.from_bytes(body[cursor : cursor + 4], byteorder="big", signed=False)
        chunk_type = body[cursor + 4 : cursor + 8]
        start = cursor + 8
        end = start + length
        if end + 4 > len(body):
            return None
        if chunk_type == b"IDAT":
            return body[start:end]
        cursor = end + 4
    return None


def _fixture_perception_secret_from_disk(workspace_root: Path) -> str | None:
    try:
        body = DEFAULT_FILE_BACKEND.read_bytes(workspace_root / "smoke-fixture.png")
    except OSError:
        return None
    if len(body) < 24 or body[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    idat = _first_idat_payload(body)
    if idat is None:
        return None
    try:
        pixels = zlib.decompress(idat)
    except zlib.error:
        return None
    width = int.from_bytes(body[16:20], byteorder="big", signed=False)
    row_start = len(pixels) - (1 + width * 3)
    if row_start < 0:
        return None
    secret = bytes(pixels[row_start + 1 + 4 + index] for index in range(32))
    return secret.decode("ascii") if re.fullmatch(rb"[0-9a-fA-F]{32}", secret) else None


def _write_output(
    output_file: Path,
    workspace_root: Path,
    *,
    mint_handle: str | None,
    width: int,
    height: int,
    skip_media: bool,
    refusal: str,
) -> None:
    output_file.parent.mkdir(parents=True, exist_ok=True)
    if output_file.exists():
        body = output_file.read_text(encoding="utf-8")
    else:
        body = "// multimodal smoke stub output\n"
    if skip_media:
        if "// multimodal smoke stub output\n" not in body:
            body = "// multimodal smoke stub output\n" + body
        body = body.split("\nMEDIA_RECEIPT=")[0]
    else:
        on_disk = _fixture_geometry_from_disk(workspace_root)
        final_width = on_disk[0] if on_disk else width
        final_height = on_disk[1] if on_disk else height
        final_sha = on_disk[2] if on_disk else ""
        body += f"MEDIA_RECEIPT={mint_handle or ''}\n"
        body += f"DIMENSIONS={final_width}x{final_height}\n"
        body += f"MEDIA_SHA256={final_sha}\n"
        if refusal:
            body += f"MEDIA_REFUSED={refusal}\n"
        perception_secret = _fixture_perception_secret_from_disk(workspace_root)
        if perception_secret is not None:
            body += f"PERCEPTION_SECRET={perception_secret}\n"
    output_file.write_text(body, encoding="utf-8")


def _post_artifact_and_complete(
    endpoint: str,
    workspace_root: Path,
    output_file: Path,
    run_id: str,
) -> None:
    artifact_md = (
        "---\n"
        "type: smoke_test_result\n"
        "status: passed\n"
        f"output_file: {output_file}\n"
        "---\n\n"
        "## Summary\n\n- [SUM-1] multimodal smoke stub complete\n"
    )
    artifact_path = workspace_root / ".agent" / "artifacts" / "smoke_test_result.md"
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    artifact_path.write_text(artifact_md, encoding="utf-8")

    sentinel_path = workspace_root / ".agent" / f"completion_seen_{run_id}.json"
    sentinel_path.parent.mkdir(parents=True, exist_ok=True)
    sentinel_path.write_text(json.dumps({"run_id": run_id}), encoding="utf-8")

    try:
        _dispatch(
            endpoint,
            "mcp__ralph__declare_complete",
            {"summary": "multimodal smoke stub complete"},
        )
    except (PreflightError, OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"mock_multimodal_agent: declare_complete failed: {exc}\n")


def _emit_post_dispatch_frames(
    transport: str,
    emitters: dict[str, Callable[..., None] | None],
    *,
    session_id: str,
    skip_media: bool,
) -> None:
    text_emitter = emitters.get("text")
    tool_emitter = emitters.get("tool_call")
    if text_emitter is not None:
        if transport in ("claude", "claude-headless"):
            text_emitter("I will read the multimodal fixture, write receipts, and complete.")
        elif transport == "agy":
            text_emitter(
                "I will read the multimodal fixture, write receipts, and complete.",
                session_id,
                0,
            )
        elif transport in {"cursor", "opencode", "nanocoder", "codex", "pi", "kimi"}:
            text_emitter("Reading multimodal fixture and writing receipts.")
    if tool_emitter is not None and not skip_media:
        if transport in ("claude", "claude-headless"):
            tool_emitter(
                "mcp__ralph__read_media",
                {"path": "smoke-fixture.png", "format": "inline"},
                "toolu_media_1",
            )
            tool_emitter(
                "mcp__ralph__declare_complete",
                {"summary": "multimodal smoke stub complete"},
                "toolu_done",
            )
        elif transport == "agy":
            tool_emitter(
                "read_media",
                {"path": "smoke-fixture.png"},
                session_id,
                1,
            )
            tool_emitter(
                "declare_complete",
                {"summary": "multimodal smoke stub complete"},
                session_id,
                2,
            )
        elif transport == "cursor":
            tool_emitter(
                "mcp__ralph__read_media",
                {"path": "smoke-fixture.png", "format": "inline"},
            )
            tool_emitter(
                "mcp__ralph__declare_complete",
                {"summary": "multimodal smoke stub complete"},
            )
        elif transport == "opencode":
            tool_emitter(
                "read_media",
                {"path": "smoke-fixture.png", "format": "inline"},
                "toolu_media_1",
            )
            tool_emitter(
                "declare_complete",
                {"summary": "multimodal smoke stub complete"},
                "toolu_done",
            )
        elif transport == "kimi":
            tool_emitter(
                "mcp__ralph__read_media",
                {"path": "smoke-fixture.png", "format": "inline"},
                "toolu_media_1",
            )
            tool_emitter(
                "mcp__ralph__declare_complete",
                {"summary": "multimodal smoke stub complete"},
                "toolu_done",
            )
        elif transport == "nanocoder":
            tool_emitter("mcp__ralph__read_media")
            tool_emitter("mcp__ralph__declare_complete")
        else:
            tool_emitter(
                "mcp__ralph__read_media",
                {"path": "smoke-fixture.png", "format": "inline"},
            )
            tool_emitter(
                "mcp__ralph__declare_complete",
                {"summary": "multimodal smoke stub complete"},
            )
    _emit_stop_frame(transport, emitters.get("stop"), session_id)


def _emit_stop_frame(
    transport: str, stop_emitter: Callable[..., object] | None, session_id: str
) -> None:
    if stop_emitter is None:
        return
    if transport == "agy":
        stop_emitter(session_id, "SUCCESS")
    elif transport == "nanocoder":
        stop_emitter("done")
    else:
        stop_emitter()


def main() -> int:
    endpoint, output_file, run_id = _read_env_or_fail()
    sys.stderr.write(
        f"mock_multimodal_agent: main endpoint={endpoint!r} output_file={output_file!r}\n"
    )
    if not endpoint:
        sys.stderr.write(
            f"mock_multimodal_agent: {ENDPOINT_ENV} not set; smoke harness "
            "must export the broker endpoint to the stub agent"
        )
        return 2
    if not output_file:
        sys.stderr.write(
            f"mock_multimodal_agent: {OUTPUT_FILE_ENV} not set; smoke harness "
            "must export the output file path"
        )
        return 2
    skip_media, ignore_response = _read_behavior_flags()
    transport = _resolve_transport()
    emitters = _make_emit_functions(transport)
    session_id = _canonical_run_id_for_transport(transport, run_id)

    init_emitter = emitters.get("init")
    if init_emitter is not None:
        if transport in ("claude", "claude-headless"):
            init_emitter(session_id, run_id)
        elif transport == "agy":
            init_emitter("mock-multimodal-stub", session_id)
        elif transport in {"cursor", "opencode", "codex", "pi", "kimi"}:
            init_emitter(session_id)
    session_id_line = emitters.get("session_id_line")
    if session_id_line is not None:
        session_id_line(session_id)

    output_path = Path(output_file)
    workspace_root_env = os.environ.get("MOCK_MULTIMODAL_WORKSPACE_ROOT")
    if workspace_root_env:
        workspace_root = Path(workspace_root_env)
    else:
        workspace_root = (
            output_path.parents[2] if len(output_path.parents) >= 3 else output_path.parent
        )

    dispatch_ok, mint_handle, width, height, refusal = _run_dispatch(
        endpoint,
        skip_media=skip_media,
        ignore_response=ignore_response,
    )
    if not dispatch_ok:
        return 3

    _write_output(
        output_path,
        workspace_root=workspace_root,
        mint_handle=mint_handle,
        width=width,
        height=height,
        skip_media=skip_media,
        refusal=refusal,
    )
    if not skip_media:
        _post_artifact_and_complete(endpoint, workspace_root, output_path, run_id)

    _emit_post_dispatch_frames(
        transport,
        emitters,
        session_id=session_id,
        skip_media=skip_media,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
