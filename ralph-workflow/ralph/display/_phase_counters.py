from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ralph.display._phase_exit_word import PhaseExitWord
    from ralph.display._phase_transition_detail import PhaseTransitionDetail
    from ralph.display.phase_entry_model import PhaseEntryModel


@dataclass
class PhaseCounters:
    content_blocks: int = 0
    thinking_blocks: int = 0
    tool_calls: int = 0
    errors: int = 0
    start_time: float = 0.0
    phase: str = ""
    exit_words: dict[str, PhaseExitWord] = field(default_factory=dict)
    ended_phases: dict[str, PhaseEntryModel] = field(default_factory=dict)
    transition_detail: PhaseTransitionDetail | None = None
    _calls_awaiting_a_result: int = 0

    def count_tool_activity(self, *, is_result: bool) -> None:
        if not is_result:
            self.tool_calls += 1
            self._calls_awaiting_a_result += 1
        elif self._calls_awaiting_a_result:
            self._calls_awaiting_a_result -= 1
        else:
            self.tool_calls += 1
