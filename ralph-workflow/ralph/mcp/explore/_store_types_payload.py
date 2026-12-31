from __future__ import annotations

from dataclasses import dataclass

from ralph.mcp.explore._store_types_chunk import ContentCacheChunk
from ralph.text_size import utf8_size


@dataclass(frozen=True, slots=True)
class ContentCachePayload:
    content_hash: str
    extractor_version: str
    chunks: tuple[ContentCacheChunk, ...]

    def chunk_count(self) -> int:
        return len(self.chunks)

    def chunk_bytes(self) -> int:
        return sum(utf8_size(chunk.text) for chunk in self.chunks)


__all__ = [
    "ContentCacheChunk",
    "ContentCachePayload",
]
