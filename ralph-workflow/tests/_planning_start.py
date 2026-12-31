from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from ralph.config.models import UnifiedConfig
from ralph.pipeline.retry_diagnostic import RetryDiagnosticHooks
from ralph.pipeline.run_loop import LoopContext
from ralph.policy.loader import load_policy
from ralph.policy.models import PhaseDefinition, PhaseTransition, PipelinePolicy
from ralph.workspace.scope import WorkspaceScope

SYNCED_WITH_MAIN = UnifiedConfig.model_validate(
    {
        "general": {
            "auto_integrate_enabled": True,
            "auto_integrate_target": "main",
            "auto_integrate_remote_enabled": False,
        }
    }
)


def planning_context(root: Path) -> LoopContext:
    defaults = load_policy(Path(__file__).parents[1] / "ralph" / "policy" / "defaults")
    planning = PhaseDefinition(drain="planning", transitions=PhaseTransition(on_success="complete"))
    pipeline = PipelinePolicy(
        entry_phase="planning", terminal_phase="complete", phases={"planning": planning}
    )
    return LoopContext(
        policy_bundle=defaults.model_copy(update={"pipeline": pipeline}),
        workspace_scope=WorkspaceScope(root),
        config=SYNCED_WITH_MAIN,
        active_display=MagicMock(),
        display_context=MagicMock(),
        effective_verbosity=MagicMock(),
        registry=MagicMock(),
        effective_pipeline_subscriber=None,
        controller=MagicMock(),
        config_path=None,
        cli_overrides={},
        monitor_stop=None,
        connectivity_monitor=MagicMock(),
        sleep=MagicMock(),
        is_quiet=True,
        hooks=RetryDiagnosticHooks(save_checkpoint=lambda *_: None),
    )
