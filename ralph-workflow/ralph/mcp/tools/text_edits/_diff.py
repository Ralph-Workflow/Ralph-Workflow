from __future__ import annotations

import difflib
import hashlib
import json

_DIFF_LIMIT = 3_000


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def unified_text_diff(original: str, current: str, *, label: str) -> str:
    return "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            current.splitlines(keepends=True),
            fromfile=label,
            tofile=label,
            lineterm="",
        )
    )


def diff_that_arrives_whole(
    diff: str, *, limit: int = _DIFF_LIMIT, outcome: str = "every edit was written"
) -> str:
    if len(json.dumps(diff)) <= limit:
        return diff
    kept = len(diff)
    while len(json.dumps(diff[:kept])) > limit:
        kept = min(kept - 1, kept * limit // len(json.dumps(diff[:kept])))
    return f"{diff[:kept]}\n[diff shortened from {len(diff)} characters; {outcome}]"
