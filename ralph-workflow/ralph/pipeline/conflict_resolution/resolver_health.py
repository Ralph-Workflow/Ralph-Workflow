from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ralph.pipeline.conflict_resolution.graph import PHASE_RESOLUTION
from ralph.recovery.attempt_facts import AttemptFacts

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from ralph.recovery.controller import RecoveryController

__all__ = [
    "ResolverChoice",
    "choose_resolver",
    "record_resolver_failure",
    "record_resolver_success",
]


@dataclass(frozen=True, slots=True)
class ResolverChoice:
    agent: str | None
    wait_ms: int


def choose_resolver(
    controller: RecoveryController,
    candidates: Sequence[str],
    *,
    target_root: Path | None = None,
) -> ResolverChoice:
    if not candidates:
        return ResolverChoice(agent=None, wait_ms=0)
    if target_root is not None:
        from ralph.pipeline._integration_diagnostic_handoff import check_target_worktree_context

        failure_reason = check_target_worktree_context(target_root)
        if failure_reason is not None:
            return ResolverChoice(agent=None, wait_ms=0)
    selection = controller.preferred_agent_index(PHASE_RESOLUTION, candidates)
    if selection.agent is not None:
        return ResolverChoice(agent=selection.agent, wait_ms=0)
    return ResolverChoice(
        agent=None,
        wait_ms=controller.earliest_available_wait_ms(PHASE_RESOLUTION, list(candidates)),
    )


def record_resolver_failure(
    controller: RecoveryController,
    agent: str,
    raw_failure: BaseException | str | None,
    *,
    facts: AttemptFacts | None = None,
    workspace_changed: bool | None = False,
) -> None:
    exc: BaseException | None = raw_failure if isinstance(raw_failure, BaseException) else None
    controller.finalize_attempt(
        PHASE_RESOLUTION,
        agent,
        facts=facts
        if facts is not None
        else AttemptFacts(
            artifact_valid=False,
            workspace_changed=workspace_changed,
        ),
        attempt_failed=True,
        exc=exc,
    )


def record_resolver_success(controller: RecoveryController, agent: str) -> None:
    controller.finalize_attempt(
        PHASE_RESOLUTION,
        agent,
        facts=AttemptFacts(artifact_valid=True, workspace_changed=False),
        attempt_failed=False,
    )
