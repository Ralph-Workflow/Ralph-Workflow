from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ralph.mcp.tools.workspace._media_capture import MediaCaptureCellResult


class CaptureInSteps(NamedTuple):
    finished: Mapping[str, MediaCaptureCellResult]
    failed_before: frozenset[str]
    reply_by: float
    reply_by_after_a_failure: float


__all__ = ["CaptureInSteps"]
