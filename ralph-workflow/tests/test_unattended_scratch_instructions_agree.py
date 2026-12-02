from __future__ import annotations

from pathlib import Path

import ralph.prompts

_UNATTENDED = (
    Path(ralph.prompts.__file__).parent / "templates" / "shared" / "_unattended_mode.jinja"
)


def _text() -> str:
    return " ".join(_UNATTENDED.read_text(encoding="utf-8").split())


def test_the_scratch_dir_is_named_as_an_allowed_place_under_dot_agent() -> None:
    text = _text()
    assert "$RALPH_SCRATCH_DIR" in text
    assert "`.agent/scratch`" in text
    assert "Write under `.agent/` only when instructed;" not in text


def test_scratch_is_kept_out_of_the_home_directory() -> None:
    assert "home directory" in _text()
