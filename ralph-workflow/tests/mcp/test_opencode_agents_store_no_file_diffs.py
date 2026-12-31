from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.transport.opencode import build_opencode_provider_config

if TYPE_CHECKING:
    from pathlib import Path

_ENDPOINT = "http://127.0.0.1:9999/mcp"


@pytest.fixture(autouse=True)
def _own_opencode_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("OPENCODE_TEST_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OPENCODE_TEST_MANAGED_CONFIG_DIR", str(tmp_path / "managed"))
    monkeypatch.delenv("OPENCODE_CONFIG", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("OPENCODE_DISABLE_PROJECT_CONFIG", raising=False)


def _built(tmp_path: Path, existing: str | None = None) -> dict[str, object]:
    workspace = tmp_path / "repo"
    (workspace / ".git").mkdir(parents=True, exist_ok=True)
    text, _ = build_opencode_provider_config(existing, _ENDPOINT, workspace_path=workspace)
    decoded = json.loads(text)
    assert isinstance(decoded, dict)
    return decoded


def test_opencode_is_told_not_to_snapshot_the_project(tmp_path: Path) -> None:
    assert _built(tmp_path)["snapshot"] is False


@pytest.mark.parametrize("chosen", [True, False])
def test_a_snapshot_value_passed_in_the_environment_is_kept(tmp_path: Path, chosen: bool) -> None:
    assert _built(tmp_path, json.dumps({"snapshot": chosen}))["snapshot"] is chosen


@pytest.mark.parametrize(
    "location",
    ["xdg/opencode/opencode.jsonc", "repo/opencode.json", "home/.opencode/opencode.json"],
)
def test_a_snapshot_value_in_the_users_own_config_is_not_overridden(
    tmp_path: Path, location: str
) -> None:
    config = tmp_path / location
    config.parent.mkdir(parents=True)
    config.write_text('{"snapshot": true}', encoding="utf-8")

    assert "snapshot" not in _built(tmp_path)
