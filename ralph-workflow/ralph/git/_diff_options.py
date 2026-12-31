from __future__ import annotations

import os
from typing import Final

EVERY_STATUS_ARGS: Final[tuple[str, ...]] = ("--ignore-submodules=dirty",)

EVERY_CHANGE_ARGS: Final[tuple[str, ...]] = (
    *EVERY_STATUS_ARGS,
    "--no-ext-diff",
    "--no-textconv",
    "--no-relative",
)

EVERY_CHANGE_PATCH_ARGS: Final[tuple[str, ...]] = (
    *EVERY_CHANGE_ARGS,
    "--no-color",
    "--submodule=short",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)

APPLICABLE_PATCH_ARGS: Final[tuple[str, ...]] = (
    *EVERY_CHANGE_PATCH_ARGS,
    "--binary",
    "--full-index",
    "--no-renames",
    "--unified=3",
    f"-O{os.devnull}",
)

APPLY_PATCH_ARGS: Final[tuple[str, ...]] = ("--whitespace=nowarn", "--no-ignore-whitespace")

__all__ = [
    "APPLICABLE_PATCH_ARGS",
    "APPLY_PATCH_ARGS",
    "EVERY_CHANGE_ARGS",
    "EVERY_CHANGE_PATCH_ARGS",
    "EVERY_STATUS_ARGS",
]
