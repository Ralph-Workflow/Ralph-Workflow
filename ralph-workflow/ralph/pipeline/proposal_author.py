from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.pipeline.effects import FanOutEffect, InvokeAgentEffect

if TYPE_CHECKING:
    from ralph.pipeline.effects import Effect
    from ralph.pipeline.state import PipelineState
    from ralph.policy.models import PhaseDefinition, PipelinePolicy


def proposal_phase_of(review: PhaseDefinition) -> str:
    return review.transitions.on_reject or "development"


def proposal_is_reviewed(phase: str, policy: PipelinePolicy) -> bool:
    return any(
        definition.role == "commit_review" and proposal_phase_of(definition) == phase
        for definition in policy.phases.values()
    )


def with_proposal_author(
    state: PipelineState, effect: Effect, policy: PipelinePolicy
) -> PipelineState:
    if not isinstance(effect, InvokeAgentEffect | FanOutEffect):
        return state
    phase = effect.phase or state.phase
    if not proposal_is_reviewed(phase, policy):
        return state
    if isinstance(effect, InvokeAgentEffect):
        return state.copy_with(proposal_author=effect.agent_name)
    chain = state.chain_for_phase(phase)
    if chain is None or chain.current_index >= len(chain.agents):
        return state.copy_with(proposal_author=None)
    return state.copy_with(proposal_author=chain.agents[chain.current_index])


__all__ = ["proposal_is_reviewed", "proposal_phase_of", "with_proposal_author"]
