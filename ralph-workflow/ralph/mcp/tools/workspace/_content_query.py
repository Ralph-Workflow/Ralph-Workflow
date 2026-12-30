from __future__ import annotations

from typing import NamedTuple


class ContentQuery(NamedTuple):
    pattern: str
    is_regex: bool
    case_sensitive: bool
    whole_word: bool
    include_ignored: bool
    context_before: int
    context_after: int
    max_file_bytes: int
