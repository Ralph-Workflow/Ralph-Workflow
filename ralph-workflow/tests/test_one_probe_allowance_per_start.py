from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.cli.commands import run as run_module
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.project_policy import cli_integration
from ralph.recovery.probe_allowance import ProbeAllowance, probe_allowance_of_this_run
from ralph.workspace import WorkspaceScope

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_the_policy_check_and_the_pipeline_of_a_start_share_one_probe_allowance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[ProbeAllowance | None] = []

    def note(*_args: object, **_kwargs: object) -> int:
        seen.append(probe_allowance_of_this_run())
        return 0

    for name, folder in (("HOME", "home"), ("XDG_CONFIG_HOME", "xdg"), ("XDG_CACHE_HOME", "cache")):
        monkeypatch.setenv(name, str(tmp_path / folder))
    root = tmp_path / "project"
    (root / ".agent").mkdir(parents=True)
    (root / "PROMPT.md").write_text("prompt", encoding="utf-8")
    for name, stand_in in (
        ("validate_required_inputs", lambda _scope: None),
        ("load_config", lambda *_args, **_kwargs: UnifiedConfig()),
        ("load_policy_for_workspace_scope", lambda *_args, **_kwargs: None),
        ("resolve_workspace_scope", lambda: WorkspaceScope(root)),
        ("sync_shipped_skills", lambda *_args, **_kwargs: None),
    ):
        monkeypatch.setattr(run_module, name, stand_in)
    monkeypatch.setattr(run_module.state, "run_func", note)
    monkeypatch.setattr(cli_integration, "run_project_policy_readiness", note)

    for _start in range(2):
        assert run_module.run_pipeline(display_context=make_display_context()) == 0

    policy, pipeline, next_policy, next_pipeline = seen
    assert policy is not None
    assert policy is pipeline
    assert next_policy is next_pipeline
    assert next_policy is not policy
    assert probe_allowance_of_this_run() is None
