from __future__ import annotations

import importlib.metadata
import importlib.util
import shlex
import sys
from dataclasses import dataclass

from packaging.requirements import Requirement


@dataclass(frozen=True)
class BaselineProblem:
    capability: str
    fault: str
    repair: str


def _allowed_versions(package: str) -> str:
    try:
        declared = importlib.metadata.requires("ralph-workflow") or []
    except importlib.metadata.PackageNotFoundError:
        return package
    for line in declared:
        requirement = Requirement(line)
        if requirement.name == package and requirement.marker is None:
            return f"{package}{requirement.specifier}"
    return package


def reinstall_command(packages: tuple[str, ...]) -> str:
    installer: tuple[str, ...]
    if importlib.util.find_spec("pip") is not None:
        installer = (sys.executable, "-m", "pip", "install", "--force-reinstall")
    else:
        installer = ("uv", "pip", "install", "--python", sys.executable, "--reinstall")
    return shlex.join((*installer, *map(_allowed_versions, packages)))


__all__ = ["BaselineProblem", "reinstall_command"]
