from __future__ import annotations

import tomllib
from pathlib import Path

from packaging.requirements import Requirement

from ralph.checked_accessors import as_object_dict, as_str_list

PYPROJECT_PATH = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_an_install_cannot_get_a_selectolax_without_the_used_parser() -> None:
    text = PYPROJECT_PATH.read_text(encoding="utf-8")
    declared = as_str_list(as_object_dict(tomllib.loads(text)["project"])["dependencies"])
    allowed = next(
        requirement.specifier
        for requirement in map(Requirement, declared)
        if requirement.name == "selectolax"
    )

    assert allowed.contains("0.4.9")
    assert not allowed.contains("1.0.0")
