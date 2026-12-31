from __future__ import annotations

import os
import shutil
from importlib import import_module
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from loguru import logger

from ralph.agents.agent_install_links import install_url_for
from ralph.onboarding import (
    STARTER_PROMPT_SENTINEL,
    missing_prompt_validation_hint,
    starter_prompt_validation_hint,
)
from ralph.policy.validation._checkpoint_policy_mismatch_error import (
    CheckpointPolicyMismatchError,
)
from ralph.policy.validation._phase_validators import (
    _validate_analysis_phase,
    _validate_commit_phase_loop_resets,
    _validate_commit_phase_post_commit_routes,
    _validate_commit_review_phase,
    _validate_loop_policy_role,
    _validate_rejection_counter_not_reset,
    _validate_review_phase,
    _validate_skip_invocation_has_on_success,
    _validate_terminal_phase,
    _validate_verification_phase,
)
from ralph.policy.validation._pipeline_validators import (
    _validate_commit_review_policy,
    _validate_no_legacy_phase_constants,
    _validate_post_commit_routes_complete,
    _validate_reachability,
    _validate_recovery_failed_route,
    _validate_review_phase_outcome_complete,
    _validate_shared_drain_history_consistency,
    _validate_terminal_failure_phase_declared,
    _validate_tracked_counters_have_positive_max,
)
from ralph.policy.validation._policy_validation_error import PolicyValidationError
from ralph.pro_support.prompt import resolve_effective_prompt_path
from ralph.program_name import started_command

_BLOCK_BASED_POLICY_FORMAT_VERSION = 2
_UNSET_PHASE = "__unset__"


@runtime_checkable
class _AgyAliasHelpModule(Protocol):
    def agy_alias_help(self) -> str: ...

    def agy_models_error(self) -> str | None: ...


@runtime_checkable
class _AgentSupport(Protocol):
    name: str
    cmd: str


@runtime_checkable
class _BuiltinAgentModule(Protocol):
    def builtin_supports(self) -> tuple[_AgentSupport, ...]: ...


if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.agents.registry import AgentRegistry
    from ralph.pipeline.state import PipelineState
    from ralph.policy.models._agents_policy import AgentsPolicy
    from ralph.policy.models._pipeline_policy import PipelinePolicy
    from ralph.policy.models._policy_bundle import PolicyBundle
    from ralph.workspace.scope import WorkspaceScope


def validate_phase_exists_in_policy(
    phase: str,
    policy: PipelinePolicy,
) -> None:
    if phase not in policy.phases:
        raise CheckpointPolicyMismatchError(
            checkpoint_phase=phase,
            valid_phases=set(policy.phases.keys()),
        )


def validate_checkpoint_compatible(
    checkpoint_phase: str,
    bundle: PolicyBundle,
) -> None:
    validate_phase_exists_in_policy(checkpoint_phase, bundle.pipeline)


def validate_drain_bound(
    drain: str,
    bundle: PolicyBundle,
) -> None:
    if drain not in bundle.agents.agent_drains:
        raise ValueError(
            f"Drain '{drain}' is not bound in agents.toml. "
            f"Available drains: {sorted(bundle.agents.agent_drains.keys())}"
        )


def validate_chain_exists(
    chain: str,
    bundle: PolicyBundle,
) -> None:
    if chain not in bundle.agents.agent_chains:
        raise ValueError(
            f"Chain '{chain}' is not defined in agents.toml. "
            f"Available chains: {sorted(bundle.agents.agent_chains.keys())}"
        )


def validate_drain_contracts(bundle: PolicyBundle) -> None:
    if not bundle.agents.forbid_sibling_drain_inference:
        return

    required_drains: set[str] = {
        phase_def.drain
        for phase_name, phase_def in bundle.pipeline.phases.items()
        if phase_name != bundle.pipeline.terminal_phase and phase_def.role != "terminal"
    }

    unbound_drains: list[str] = [
        drain for drain in required_drains if drain not in bundle.agents.agent_drains
    ]

    if unbound_drains:
        raise PolicyValidationError(
            f"Implicit sibling-drain inference is forbidden, but the following "
            f"pipeline drains lack explicit chain bindings: {sorted(unbound_drains)}. "
            f"Each drain used by a non-terminal pipeline phase must have an explicit "
            f"'chain' binding in agents.toml when forbid_sibling_drain_inference=true."
        )

    drains_without_class: list[str] = [
        drain
        for drain in required_drains
        if drain in bundle.agents.agent_drains
        and bundle.agents.agent_drains[drain].drain_class is None
    ]

    if drains_without_class:
        raise PolicyValidationError(
            f"Implicit sibling-drain inference is forbidden, but the following "
            f"pipeline drains have no explicit drain_class: {sorted(drains_without_class)}. "
            f"Set drain_class on each drain in agents.toml "
            f"(one of: planning, development, analysis, review, fix, commit)."
        )


def validate_cli_counter_overrides(
    policy: PipelinePolicy,
    cli_counter_overrides: dict[str, int],
    errors: list[str],
) -> None:
    declared = set(policy.budget_counters.keys())
    unknown = sorted(k for k in cli_counter_overrides if k not in declared)
    if unknown:
        declared_list = sorted(declared) if declared else ["(none declared)"]
        errors.append(
            f"--counter override(s) {unknown} are not declared in pipeline.budget_counters. "
            f"Declared counters: {declared_list}. "
            f"Add [budget_counters.<name>] to pipeline.toml or remove the --counter flag."
        )


def validate_policy_completeness(
    bundle: PolicyBundle,
    *,
    cli_counter_overrides: dict[str, int] | None = None,
) -> None:
    errors: list[str] = []
    policy = bundle.pipeline
    terminal_phase = policy.terminal_phase

    for phase_name, phase_def in policy.phases.items():
        if phase_name == terminal_phase or phase_def.role == "terminal":
            _validate_terminal_phase(phase_name, phase_def, errors)
            continue

        role = phase_def.role
        if role is None:
            errors.append(
                f"phases.{phase_name}: 'role' is required. "
                f"Set role='execution'|'analysis'|'review'|'commit'|'verification'|'terminal'. "
                f"Run `{started_command('--regenerate-config')}` to get an updated pipeline.toml template."
            )
            continue

        if role == "analysis":
            _validate_analysis_phase(phase_name, phase_def, bundle, errors)

        if role == "review":
            _validate_review_phase(phase_name, phase_def, errors)

        if role == "commit":
            if phase_def.commit_policy is None:
                errors.append(
                    f"phases.{phase_name}: role='commit' requires commit_policy "
                    f"(requires_artifact, increments_counter, loop_resets)"
                )
            else:
                _validate_commit_phase_loop_resets(phase_name, phase_def, policy, errors)
                _validate_commit_phase_post_commit_routes(phase_name, phase_def, policy, errors)

        if role == "verification":
            _validate_verification_phase(phase_name, phase_def, policy, errors)

        if role == "commit_review":
            _validate_commit_review_phase(phase_name, phase_def, bundle, errors)

        _validate_loop_policy_role(phase_name, phase_def, errors)
        _validate_skip_invocation_has_on_success(phase_name, phase_def, errors)

    _validate_recovery_failed_route(policy, errors)
    _validate_rejection_counter_not_reset(policy, errors)
    _validate_no_legacy_phase_constants(policy, errors)
    _validate_reachability(policy, errors)
    _validate_post_commit_routes_complete(policy, errors)
    _validate_review_phase_outcome_complete(policy, errors)
    _validate_terminal_failure_phase_declared(policy, errors)
    _validate_tracked_counters_have_positive_max(policy, errors)
    _validate_shared_drain_history_consistency(policy, errors)
    _validate_commit_review_policy(policy, errors)

    if cli_counter_overrides:
        validate_cli_counter_overrides(policy, cli_counter_overrides, errors)

    if errors:
        raise PolicyValidationError(
            "Policy completeness validation failed:\n" + "\n".join(f"  {e}" for e in errors),
            source="completeness",
        )


def get_drain_resolution_matrix(bundle: PolicyBundle) -> dict[str, dict[str, str]]:
    matrix: dict[str, dict[str, str]] = {}
    for drain_name in bundle.agents.agent_drains:
        drain_config = bundle.agents.agent_drains[drain_name]
        chain_name = drain_config.chain
        chain_config = bundle.agents.agent_chains.get(chain_name)

        matrix[drain_name] = {
            "chain": chain_name,
            "agents": ",".join(chain_config.agents) if chain_config else "",
            "max_retries": str(chain_config.max_retries) if chain_config else "",
        }
    return matrix


def _warn_on_agy_listing_error(configured_agy: list[str]) -> None:
    registry: object = import_module("ralph.agents.registry")
    if not isinstance(registry, _AgyAliasHelpModule):
        raise TypeError("ralph.agents.registry lacks agy_alias_help")
    agy_error = registry.agy_models_error()
    if agy_error is not None:
        logger.warning(
            "AGY error: {}. Using the configured AGY models as written ({}); AGY itself "
            "rejects an unknown model when the agent runs. Ralph keeps no built-in AGY "
            "model list.",
            agy_error,
            ", ".join(configured_agy),
        )


def _agy_help_for(unresolved_agy: list[str]) -> str:
    if not unresolved_agy:
        return ""
    registry: object = import_module("ralph.agents.registry")
    if not isinstance(registry, _AgyAliasHelpModule):
        raise TypeError("ralph.agents.registry lacks agy_alias_help")
    agy_error = registry.agy_models_error()
    if agy_error is not None:
        raise PolicyValidationError(
            f"AGY error: {agy_error}. These chains cannot be checked until "
            "`agy models` answers: "
            + "; ".join(unresolved_agy)
            + ". Ralph keeps no built-in AGY model list."
        )
    return f" {registry.agy_alias_help()}"


def validate_agent_chains_satisfiable(
    bundle: PolicyBundle,
    agent_registry: AgentRegistry,
    *,
    warn: Callable[[str], None] | None = None,
) -> None:
    configured_agy = sorted(
        {
            agent_name
            for chain_config in bundle.agents.agent_chains.values()
            for agent_name in chain_config.agents
            if agent_name.startswith("agy/")
        }
    )
    if configured_agy:
        _warn_on_agy_listing_error(configured_agy)
    fatal: list[str] = []
    fatal_agy: list[str] = []
    skipped: list[str] = []
    skipped_agy: list[str] = []
    for chain_name, chain_config in bundle.agents.agent_chains.items():
        unknown = [name for name in chain_config.agents if agent_registry.get(name) is None]
        if not unknown:
            continue
        whole_chain = len(unknown) == len(chain_config.agents)
        lines = fatal if whole_chain else skipped
        agy_lines = fatal_agy if whole_chain else skipped_agy
        lines.extend(f"chain '{chain_name}' references unknown agent '{name}'" for name in unknown)
        agy_lines.extend(
            f"chain '{chain_name}' uses '{name}'" for name in unknown if name.startswith("agy/")
        )

    if fatal:
        raise PolicyValidationError(
            "Agent chains reference unknown agents (check configuration, not PATH): "
            + "; ".join(fatal)
            + _agy_help_for(fatal_agy)
        )
    if skipped:
        message = (
            "Agent chains reference unknown fallback agents, which will be skipped "
            "(check configuration, not PATH): " + "; ".join(skipped) + _agy_help_for(skipped_agy)
        )
        if warn is None:
            logger.warning(message)
        else:
            warn(message)


def validate_chain_agents_on_path(
    agents: AgentsPolicy,
    *,
    available: Callable[[str], bool] | None = None,
    warn: Callable[[str], None] | None = None,
) -> None:
    builtin: object = import_module("ralph.agents.builtin")
    if not isinstance(builtin, _BuiltinAgentModule):
        raise TypeError("ralph.agents.builtin lacks builtin_supports")
    supports = {support.name: support for support in builtin.builtin_supports()}

    def is_available(agent_name: str) -> bool:
        if available is not None:
            return available(agent_name)
        base_name = agent_name.split("/", 1)[0]
        support = supports.get(base_name)
        override_name = {
            "agy": "RALPH_AGY_BINARY",
            "cursor": "RALPH_CURSOR_BINARY",
            "opencode": "RALPH_OPENCODE_BINARY",
        }.get(base_name)
        command = os.environ.get(override_name) if override_name is not None else None
        return (
            support is not None
            and isinstance(support, _AgentSupport)
            and shutil.which((command or support.cmd).split(maxsplit=1)[0]) is not None
        )

    used_chains = {drain.chain for drain in agents.agent_drains.values()}
    for chain_name in used_chains:
        entries = agents.agent_chains[chain_name].agents
        missing = [entry for entry in entries if not is_available(entry)]
        if len(missing) == len(entries):
            install_hints = "; ".join(
                f"{entry.split('/', 1)[0]}: {install_url_for(entry.split('/', 1)[0]) or 'no install link available'}"
                for entry in missing
            )
            raise PolicyValidationError(
                f"Agent chain '{chain_name}' has no CLI available on PATH ({', '.join(missing)}). "
                f"Install: {install_hints}. WHY: Ralph cannot start this chain. FIX: install a CLI "
                "or edit [agent_chains] in ralph-workflow.toml and [agents.<name>] in "
                f"ralph-workflow-agents.toml, then run `{started_command('--diagnose')}`."
            )
        if missing and warn is not None:
            warn(
                f"Agent chain '{chain_name}' has unavailable fallback entries: {', '.join(missing)}. "
                "The available entry will be used."
            )


def validate_recovery_config(bundle: PolicyBundle) -> None:
    for chain_name, chain_config in bundle.agents.agent_chains.items():
        if chain_config.max_retries < 0:
            raise PolicyValidationError(
                f"Chain '{chain_name}' has invalid "
                f"max_retries={chain_config.max_retries}; must be >= 0"
            )


def _is_terminal_checkpoint(state: PipelineState, bundle: PolicyBundle) -> bool:
    try:
        terminal_phases = {bundle.pipeline.terminal_phase, *bundle.pipeline.terminal_states()}
    except AttributeError:
        return False
    return state.phase in terminal_phases


def validate_checkpoint_against_policy(
    state: PipelineState,
    bundle: PolicyBundle,
) -> None:
    try:
        entry_block = bundle.pipeline.entry_block
    except AttributeError:
        entry_block = None
    wrong_version = state.policy_format_version != _BLOCK_BASED_POLICY_FORMAT_VERSION
    if entry_block is not None and wrong_version:
        raise PolicyValidationError(
            "Cannot resume from this obsolete checkpoint: it was saved before "
            "the block-based policy format redesign. Preserve the checkpoint "
            "for inspection and start fresh with --no-resume or regenerate "
            "policy/config before rerunning."
        )
    validate_phase_exists_in_policy(state.phase, bundle.pipeline)
    entry_phase: str = state.policy_entry_phase
    if entry_phase not in (_UNSET_PHASE, ""):
        validate_phase_exists_in_policy(entry_phase, bundle.pipeline)
    if (
        state.current_drain is not None
        and state.current_drain not in bundle.agents.agent_drains
        and not _is_terminal_checkpoint(state, bundle)
    ):
        raise PolicyValidationError(
            f"Checkpoint references drain '{state.current_drain}' which is not bound "
            f"in agents.toml. Available drains: {sorted(bundle.agents.agent_drains.keys())}"
        )


def validate_required_inputs(workspace_scope: WorkspaceScope) -> None:
    prompt_path = resolve_effective_prompt_path(workspace_scope.root, os.environ)
    if not prompt_path.exists():
        raise PolicyValidationError(
            f"Required input file not found: {prompt_path}. " + missing_prompt_validation_hint()
        )
    if not prompt_path.is_file():
        raise PolicyValidationError(f"Required input is not a file: {prompt_path}")
    if not prompt_path.stat().st_size > 0:
        raise PolicyValidationError(
            f"Required input file is empty: {prompt_path}. "
            f"Run `{started_command('--init')}` to scaffold a starter template, then edit it with your task."
        )
    content = prompt_path.read_text(encoding="utf-8")
    if STARTER_PROMPT_SENTINEL in content:
        raise PolicyValidationError(
            f"PROMPT.md at {prompt_path} is still the `{started_command('--init')}` starter template. "
            + starter_prompt_validation_hint()
        )
