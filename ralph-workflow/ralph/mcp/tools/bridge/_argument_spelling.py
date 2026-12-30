from __future__ import annotations


def spelling(name: str) -> str:
    return "".join(char for char in name.lower() if char.isalnum())


__all__ = ["spelling"]
