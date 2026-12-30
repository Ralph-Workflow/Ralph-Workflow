from __future__ import annotations

from ralph._typed_attrs import read_attr
from ralph.mcp.multimodal._codex_images import codex_image_refusal
from ralph.mcp.multimodal.capabilities import (
    UNKNOWN_IDENTITY,
    MultimodalModelIdentity,
    ResolvedCapabilityProfile,
    resolve_capability_profile,
)


def _session_model_identity(session: object) -> MultimodalModelIdentity:
    raw: object = read_attr(session, "model_identity", None)
    return raw if isinstance(raw, MultimodalModelIdentity) else UNKNOWN_IDENTITY


def session_capability_profile(session: object) -> ResolvedCapabilityProfile:
    caller: object = read_attr(session, "caller_capability_profile", None)
    if isinstance(caller, ResolvedCapabilityProfile):
        return caller
    raw: object = read_attr(session, "capability_profile", None)
    if isinstance(raw, ResolvedCapabilityProfile):
        return raw
    return resolve_capability_profile(_session_model_identity(session))


def session_image_refusal(session: object, subject: str) -> str | None:
    version: object = read_attr(session, "codex_client_version", None)
    return codex_image_refusal(
        subject,
        transport=session_capability_profile(session).identity.transport,
        client_version=version if isinstance(version, str) else None,
    )
