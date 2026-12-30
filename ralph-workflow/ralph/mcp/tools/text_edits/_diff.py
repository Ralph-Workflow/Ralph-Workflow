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


def diff_that_arrives_whole(diff: str) -> str:
    if len(json.dumps(diff)) <= _DIFF_LIMIT:
        return diff
    kept = len(diff)
    while len(json.dumps(diff[:kept])) > _DIFF_LIMIT:
        kept = min(kept - 1, kept * _DIFF_LIMIT // len(json.dumps(diff[:kept])))
    return f"{diff[:kept]}\n[diff shortened from {len(diff)} characters; every edit was written]"
