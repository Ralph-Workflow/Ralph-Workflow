from __future__ import annotations

import base64
import json
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING

from pytest import raises

from ralph.agents.invoke import (
    InvokeOptions,
    MissingCredentialsError,
    invoke_agent,
    resolve_invocation_runtime,
)
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig

if TYPE_CHECKING:
    import pytest

_DAY = 86_400.0


def _jwt_expiring_at(epoch_seconds: float) -> str:
    def encode(part: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()

    return f"{encode({'alg': 'none'})}.{encode({'exp': int(epoch_seconds)})}.signature"


def _operator_with_ide_login(tmp_path: Path, ide_token: str) -> Path:
    operator_home = tmp_path / "operator-home"
    state_db = operator_home / "Library/Application Support/Cursor/User/globalStorage/state.vscdb"
    state_db.parent.mkdir(parents=True)
    with sqlite3.connect(state_db) as connection:
        connection.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
        connection.execute(
            "INSERT INTO ItemTable VALUES (?, ?)", ("cursorAuth/accessToken", ide_token)
        )
        connection.execute(
            "INSERT INTO ItemTable VALUES (?, ?)", ("cursorAuth/refreshToken", ide_token)
        )
    return operator_home


def _projected_access_token(agent_env: dict[str, str]) -> object:
    payload: dict[str, object] = json.loads(
        (Path(agent_env["HOME"]) / ".cursor" / "auth.json").read_text(encoding="utf-8")
    )
    return payload.get("accessToken")


def test_a_valid_keychain_login_wins_over_an_expired_ide_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    keychain_token = _jwt_expiring_at(now + 50 * _DAY)
    operator_home = _operator_with_ide_login(tmp_path, _jwt_expiring_at(now - 100 * _DAY))
    monkeypatch.setenv("HOME", str(operator_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    keychain = {"cursor-access-token": keychain_token, "cursor-refresh-token": keychain_token}

    with (
        InvokeOptions.platform_override("darwin"),
        InvokeOptions.keychain_reader_override(keychain.get),
    ):
        runtime = resolve_invocation_runtime(
            AgentConfig(cmd="agent", transport=AgentTransport.CURSOR),
            extra_env={},
            workspace_path=tmp_path,
        )

    try:
        assert runtime.agent_env is not None
        assert _projected_access_token(runtime.agent_env) == keychain_token
    finally:
        assert runtime.cleanup is not None
        runtime.cleanup()


def test_an_expired_auth_file_does_not_shadow_a_valid_ide_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    ide_token = _jwt_expiring_at(now + 10 * _DAY)
    operator_home = _operator_with_ide_login(tmp_path, ide_token)
    stale_auth = operator_home / ".cursor" / "auth.json"
    stale_auth.parent.mkdir(parents=True, exist_ok=True)
    stale_auth.write_text(
        json.dumps({"accessToken": _jwt_expiring_at(now - _DAY)}), encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(operator_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    with (
        InvokeOptions.platform_override("darwin"),
        InvokeOptions.keychain_reader_override(dict[str, str]().get),
    ):
        runtime = resolve_invocation_runtime(
            AgentConfig(cmd="agent", transport=AgentTransport.CURSOR),
            extra_env={},
            workspace_path=tmp_path,
        )

    try:
        assert runtime.agent_env is not None
        assert _projected_access_token(runtime.agent_env) == ide_token
    finally:
        assert runtime.cleanup is not None
        runtime.cleanup()


def _no_workspace_monitor(_workspace_path: Path, _classifier: object) -> None:
    return None


def test_only_expired_logins_fail_before_spawn_naming_when_each_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt_file = tmp_path / "PROMPT.md"
    prompt_file.write_text("task", encoding="utf-8")
    operator_home = _operator_with_ide_login(tmp_path, _jwt_expiring_at(time.time() - 100 * _DAY))
    monkeypatch.setenv("HOME", str(operator_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    monkeypatch.setattr(
        "ralph.agents.invoke.run_subprocess_and_read_lines",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("must not spawn")),
    )

    with (
        InvokeOptions.platform_override("darwin"),
        InvokeOptions.keychain_reader_override(dict[str, str]().get),
        raises(MissingCredentialsError) as refusal,
    ):
        list(
            invoke_agent(
                AgentConfig(cmd="agent", transport=AgentTransport.CURSOR),
                str(prompt_file),
                options=InvokeOptions(
                    show_progress=False,
                    workspace_path=tmp_path,
                    workspace_monitor_factory=_no_workspace_monitor,
                ),
            )
        )

    assert "Cursor IDE login expired" in refusal.value.stderr
