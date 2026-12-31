from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

import ralph
from ralph.config.loader import ConfigTomlError
from ralph.onboarding import (
    fallback_next_steps,
    github_star_cta,
    missing_prompt_validation_hint,
    starter_prompt_template,
    welcome_panel_next_steps,
)
from ralph.pipeline.auto_integrate_recovery_terminal import resume_command
from ralph.program_name import check_config_hint
from ralph.workspace.errors import WorkspaceContextError


def _hints() -> dict[str, str]:
    return {
        "check config": check_config_hint(Path("a.toml")),
        "workspace error": WorkspaceContextError(Path("a.toml"), "broken").fix,
        "unreadable config": str(ConfigTomlError(Path("a.toml"), "line 1")),
        "resume": resume_command(),
        "star": github_star_cta(),
        "missing prompt": missing_prompt_validation_hint(),
        "welcome": "\n".join(welcome_panel_next_steps()),
        "fallback": "\n".join(fallback_next_steps()),
    }


@pytest.mark.parametrize(
    ("started_as", "named", "other"),
    [
        ("rdev", "rdev", "ralph"),
        ("/home/user/.local/bin/ralph", "ralph", "rdev"),
        ("-c", "ralph", "rdev"),
    ],
)
def test_a_hint_names_the_command_that_was_started(
    monkeypatch: pytest.MonkeyPatch, started_as: str, named: str, other: str
) -> None:
    monkeypatch.setattr(sys, "argv", [started_as])

    for source, hint in _hints().items():
        assert re.search(rf"\b{named} (?:--[a-z]|star\b)", hint), (source, hint)
        assert not re.search(rf"\b{other} (?:--[a-z]|star\b)", hint), (source, hint)


def test_the_starter_prompt_file_does_not_depend_on_the_started_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["ralph"])
    written_by_ralph = starter_prompt_template()
    monkeypatch.setattr(sys, "argv", ["rdev"])

    assert starter_prompt_template() == written_by_ralph


def test_no_source_file_hard_codes_the_command_in_a_hint() -> None:
    package = Path(ralph.__file__).parent
    hard_coded = (b"ralph --", b"`ralph star")

    assert [
        str(path.relative_to(package))
        for path in package.rglob("*.py")
        if any(command in path.read_bytes() for command in hard_coded)
    ] == []
