from __future__ import annotations

__all__ = ["FilesNotPutBackError"]


class FilesNotPutBackError(RuntimeError):
    def __init__(self, cause: str, *, kept: str = "") -> None:
        super().__init__(cause)
        self.kept = kept
