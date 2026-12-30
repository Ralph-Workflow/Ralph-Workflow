from __future__ import annotations

from dataclasses import dataclass

import pytest

from ralph.mcp.artifacts.citation_verifier import (
    unconfirmed_reject_citations,
    verify_reject_citations,
)


@dataclass(frozen=True)
class _Change:
    path: str
    status: str = "M"
    is_binary: bool = False


_BARK = "assets/voice/barks/aegis_air_attack_1.ogg.import"
_DIFF: list[object] = [
    _Change(_BARK),
    *[_Change(f"assets/voice/barks/bark_{index}.ogg.import") for index in range(541)],
    *[_Change(f"assets/voice/line_{index}.ogg.import") for index in range(19)],
    _Change("automation/fabricator_director.gd"),
    _Change("tools/capture_playthrough.gd"),
    _Change("ui/hud_telemetry_helper.gd"),
]

_REAL_REASON = f"""The sealed proposal rolls back 561 tracked Godot audio import sidecars \
byte-for-byte to their state at b781ec9e^: 542 under assets/voice/barks/ and 19 directly under \
assets/voice/. For example, {_BARK} replaces uid://pg1ryvu53lph3 with uid://dus57p4fey27s. Each \
sidecar changes only its resource UID, and no corresponding .ogg payload changes.
These tracked sidecars are not disposable cache files. The three GDScript edits are not rejection \
evidence and remain recoverable from refs/ralph/proposals/afabaf1542d648b5a31187800d3ccb68/1-1."""


def test_a_reason_that_names_folders_uids_and_the_proposal_ref_stands() -> None:
    assert unconfirmed_reject_citations(_REAL_REASON, _DIFF) == ()
    assert verify_reject_citations(_REAL_REASON, _DIFF) is True


@pytest.mark.parametrize(
    ("claim", "unconfirmed"),
    [
        ("other/voice/barks/ was wiped", "other/voice/barks"),
        ("565 GDScript files were damaged", "565"),
        ("4 deleted GDScript files", "4"),
        ("ui/missing.gd was deleted", "ui/missing.gd"),
    ],
)
def test_a_claim_the_diff_contradicts_is_named(claim: str, unconfirmed: str) -> None:
    reason = f"{_BARK} was overwritten and {claim}"

    assert unconfirmed_reject_citations(reason, _DIFF) == (unconfirmed,)
    assert verify_reject_citations(reason, _DIFF) is False


@pytest.mark.parametrize(
    "reason",
    [
        "assets/voice/barks/ was damaged",
        "uid://pg1ryvu53lph3 was replaced",
        "three GDScript edits are wrong",
        "see refs/ralph/proposals/abc/1-1",
    ],
)
def test_wording_alone_is_not_evidence(reason: str) -> None:
    assert verify_reject_citations(reason, _DIFF) is False
