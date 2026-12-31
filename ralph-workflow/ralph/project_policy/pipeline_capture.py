from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from loguru import logger

from ralph.pipeline._runner_session import (
    pop_last_captured_session_id,
    set_last_captured_session_id,
)
from ralph.pipeline.agent_retry_intent import (
    pop_last_captured_retry_intent,
    set_last_captured_retry_intent,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ["pipeline_capture_kept"]


@contextmanager
def pipeline_capture_kept() -> Iterator[None]:
    session_id = pop_last_captured_session_id()
    retry_intent = pop_last_captured_retry_intent()
    try:
        yield
    finally:
        try:
            set_last_captured_retry_intent(retry_intent)
            set_last_captured_session_id(session_id)
        except (OSError, RuntimeError, ValueError, AttributeError) as exc:
            logger.debug("capture-restore failed (non-fatal): {}", exc)
