from __future__ import annotations

LONGEST_CHARACTER_TAIL = 3
_CONTINUATION_MASK = 0xC0
_CONTINUATION_MARK = 0x80


def _continues_a_character(byte: int) -> bool:
    return byte & _CONTINUATION_MASK == _CONTINUATION_MARK


def decode_text_part(data: bytes, wanted: int, *, offset: int) -> tuple[str, int]:
    end = min(wanted, len(data))
    longest_end = min(len(data), end + LONGEST_CHARACTER_TAIL) if end else 0
    while end < longest_end and _continues_a_character(data[end]):
        end += 1
    start = 0
    while offset and start < min(end, LONGEST_CHARACTER_TAIL):
        if not _continues_a_character(data[start]):
            break
        start += 1
    return data[start:end].decode("utf-8"), end


__all__ = ["LONGEST_CHARACTER_TAIL", "decode_text_part"]
