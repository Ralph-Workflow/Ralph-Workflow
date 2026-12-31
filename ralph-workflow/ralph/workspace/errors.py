from __future__ import annotations

from pathlib import Path

from ralph.program_name import check_config_hint


class WorkspaceContextError(Exception):
    __slots__ = (
        "file",
        "fix",
        "reason",
    )

    def __init__(self, file: Path, reason: str, fix: str | None = None) -> None:
        self.file = Path(file)
        self.reason = reason
        self.fix = fix or check_config_hint(self.file)
        if self.fix in self.reason:
            super().__init__(self.reason)
        else:
            super().__init__(f"{self.reason} ({self.fix})")


__all__ = ["WorkspaceContextError"]
