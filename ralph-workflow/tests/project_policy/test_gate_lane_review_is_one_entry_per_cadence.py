from __future__ import annotations

from ralph.project_policy import starters

_VERIFICATION = "verification-policy.md"


def test_the_gate_lane_review_is_one_dated_entry_per_cadence_without_run_figures() -> None:
    text = " ".join(starters.read_starter(_VERIFICATION).split())

    assert "one gate-lane review entry per cadence period" in text
    assert "replace the previous entry instead of appending another" in text
    assert "a calendar date and a pass or fail verdict, never a measured duration" in text


def test_the_review_marker_does_not_ask_to_re_record_the_gate_duration() -> None:
    review_lines = [
        line
        for line in starters.read_starter(_VERIFICATION).splitlines()
        if line.startswith("RALPH-REVIEW:")
    ]

    assert review_lines
    assert not any("still matches reality" in line for line in review_lines)
