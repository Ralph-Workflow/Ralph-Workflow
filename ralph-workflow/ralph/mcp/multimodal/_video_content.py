from __future__ import annotations

from dataclasses import dataclass

from ralph.mcp.multimodal._resource_link import RESOURCE_LINK_TYPE, resource_link_block


@dataclass(frozen=True)
class VideoContent:
    uri: str
    mime_type: str
    title: str
    modality: str = "video"
    type: str = RESOURCE_LINK_TYPE
    delivery: str = "typed_block"

    def to_dict(self) -> dict[str, object]:
        return resource_link_block(
            uri=self.uri,
            mime_type=self.mime_type,
            title=self.title,
            modality=self.modality,
            delivery=self.delivery,
        )
