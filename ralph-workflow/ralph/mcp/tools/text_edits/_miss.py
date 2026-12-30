from __future__ import annotations

_SHORTEST_LEAD = 12
_SHOWN_CHARS = 120


def describe_miss(original: str, current: str, old_text: str, index: int) -> dict[str, object]:
    message = f"No edit was written: oldText of edit {index} is not in the file."
    if old_text in original:
        message = (
            f"No edit was written: an earlier edit in this call already changed the text that "
            f"edit {index} looks for."
        )
    payload: dict[str, object] = {"status": "no_match", "edit_index": index, "message": message}
    if old_text not in original:
        payload.update(_closest_text(current, old_text))
    return payload


def _closest_text(current: str, old_text: str) -> dict[str, object]:
    for wanted in (old_text, old_text.lstrip()):
        length = _longest_prefix_found(current, wanted)
        if length < min(_SHORTEST_LEAD, len(wanted)) or length == 0:
            continue
        end = current.find(wanted[:length]) + length
        return {
            "closest_line": current.count("\n", 0, end) + 1,
            "old_text_continues": wanted[length : length + _SHOWN_CHARS],
            "file_continues": current[end : end + _SHOWN_CHARS],
        }
    return {}


def _longest_prefix_found(current: str, wanted: str) -> int:
    found, missing = 0, len(wanted) + 1
    while missing - found > 1:
        middle = (found + missing) // 2
        if wanted[:middle] in current:
            found = middle
        else:
            missing = middle
    return found
