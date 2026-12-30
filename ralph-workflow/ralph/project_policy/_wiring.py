from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.project_policy._command_outcome import CommandOutcome
    from ralph.workspace.protocol import Workspace

EXTERNAL_WIRING_PREFIX: Final[str] = "external:"
_CONTINUED_LINE = re.compile(r"\\\r?\n")
_LOCATION_SUFFIX = re.compile(r"[:#\s]")
_ACCEPTED_FORM: Final[str] = (
    'Accepted form: "wiring": "ci/gate.txt:3", "guard": "sh tools/audit.sh", where line 3 of '
    "ci/gate.txt runs `sh tools/audit.sh`; for wiring kept outside the repository, "
    f'"wiring": "{EXTERNAL_WIRING_PREFIX} <where it is defined>".'
)


def _normalized(text: str) -> str:
    joined = _CONTINUED_LINE.sub(" ", text).replace('\\"', '"').replace("`", "")
    return " ".join(joined.split())


def _wiring_file(workspace: Workspace, wiring: str) -> tuple[str, str] | None:
    stated = wiring.replace("`", "").strip(" '\"")
    for candidate in (stated, stated.rpartition(":")[0], _LOCATION_SUFFIX.split(stated)[0]):
        path = PurePosixPath(candidate)
        if not candidate or path.is_absolute() or ".." in path.parts:
            continue
        try:
            return str(path), workspace.read(str(path))
        except (OSError, ValueError):
            continue
    return None


def wiring_problem(workspace: Workspace, outcome: CommandOutcome) -> str | None:
    if outcome.wiring is None or outcome.guard is None:
        return None
    external = outcome.wiring.strip("` ").removeprefix(EXTERNAL_WIRING_PREFIX)
    if external != outcome.wiring.strip("` "):
        return f"wired outside the repository ({external.strip()}), so it is recorded as unverified"
    guard = _normalized(outcome.guard)
    if not guard:
        return "the guard is empty"
    found = _wiring_file(workspace, outcome.wiring)
    if found is None:
        return f"{outcome.wiring} names no file in the repository"
    path, text = found
    return None if guard in _normalized(text) else f"{path} does not contain `{guard}`"


def wiring_report(workspace: Workspace, outcomes: Sequence[CommandOutcome]) -> str:
    problems = [
        f"  - {outcome.command}: {problem}"
        for outcome in outcomes
        if (problem := wiring_problem(workspace, outcome)) is not None
    ]
    if not problems:
        return ""
    return "\n".join(
        (
            "project-policy-readiness: these seed proofs do not count, because Ralph Workflow "
            "could not confirm that the command runs the guard rail:",
            *problems,
            _ACCEPTED_FORM,
        )
    )


__all__ = ["wiring_problem", "wiring_report"]
