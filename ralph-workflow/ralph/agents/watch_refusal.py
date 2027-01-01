from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Final

from loguru import logger

if TYPE_CHECKING:
    from pathlib import Path

TOO_MANY_FOLDERS: Final = "watch_too_many_folders"
HOST_LIMIT_NEARLY_REACHED: Final = "watch_capacity_predicted"
COUNT_TOOK_TOO_LONG: Final = "watch_count_took_too_long"

_WHAT_IT_MEANS: Final = (
    "The run continues, but Ralph Workflow can't see an agent's file changes, so a silent agent "
    "may be stopped sooner."
)


@dataclass(frozen=True)
class WatchRefusal:
    cause: str
    limit: int = field(default=0, compare=False)
    largest_folder: str = field(default="", compare=False)
    folders_in_it: int = field(default=0, compare=False)

    @property
    def is_about_the_host(self) -> bool:
        return self.cause == HOST_LIMIT_NEARLY_REACHED

    def explain(self) -> str:
        return f"{self._why} {_WHAT_IT_MEANS} {self._what_helps}".rstrip()

    @property
    def _why(self) -> str:
        if self.cause == TOO_MANY_FOLDERS:
            return (
                f"it has more than {self.limit:,} folders, not counting the ones Ralph "
                "Workflow ignores, such as node_modules and tmp."
            )
        if self.cause == HOST_LIMIT_NEARLY_REACHED:
            return (
                f"this computer allows {self.limit:,} watched folders per user, and together with "
                "the ones already watched, this project would reach that limit."
            )
        return "counting its folders took too long."

    @property
    def _what_helps(self) -> str:
        if self.cause == HOST_LIMIT_NEARLY_REACHED:
            return "Raising fs.inotify.max_user_watches with sysctl helps."
        if self.cause == COUNT_TOOK_TOO_LONG:
            return "Ralph Workflow tries again later; you do not need to do anything."
        if not self.largest_folder:
            return ""
        return (
            f"The largest folder it found is {self.largest_folder}, with at least "
            f"{self.folders_in_it:,} folders in it. If they are old generated files, deleting "
            "them can help."
        )


def _say(workspace: Path, refusal: WatchRefusal) -> None:
    logger.warning(
        "Ralph Workflow is not watching {} for file changes: {}", workspace, refusal.explain()
    )


say_refusal_once = lru_cache(maxsize=64)(_say)


__all__ = [
    "COUNT_TOOK_TOO_LONG",
    "HOST_LIMIT_NEARLY_REACHED",
    "TOO_MANY_FOLDERS",
    "WatchRefusal",
    "say_refusal_once",
]
